"use client";

import { Box, ButtonBase, Divider, Stack, Tooltip, Typography, alpha, useTheme } from "@mui/material";
import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { ICON_NAME, ICON_SIZE, Icon } from "@p4b/ui/components/Icon";

import { markFor } from "@/lib/catalog/kind";
import { audienceLabel, connectionSubtitle, railSections } from "@/lib/utils/connections";
import type { Connection } from "@/lib/validations/connection";

import type { FetchSource } from "@/hooks/addLayer/useFetchFlow";

/** What the Connect data dialog shows beside its rail; a connection in its view, or with `mode` "edit" in the form
 * that changes its address and sign-in. */
export type ConnectView =
  | { kind: "new" }
  | { kind: "all" }
  | { kind: "connection"; id: string; mode?: "edit" }
  | { kind: FetchSource };

type GoatSource = { kind: FetchSource; icon: ICON_NAME; titleKey: string; subtitleKey: string };

/** The open data GOAT hosts itself, below the user's own connections. */
const GOAT_SOURCES: GoatSource[] = [
  {
    kind: "osm",
    icon: ICON_NAME.OSM,
    titleKey: "fetch_features_source_osm",
    subtitleKey: "fetch_features_source_osm_hint",
  },
  {
    kind: "overture",
    icon: ICON_NAME.OVERTURE,
    titleKey: "fetch_features_source_overture",
    subtitleKey: "fetch_features_source_overture_hint",
  },
  {
    kind: "street_network",
    icon: ICON_NAME.ROAD_NETWORK,
    titleKey: "fetch_features_source_street_network",
    subtitleKey: "fetch_features_source_street_network_hint",
  },
  {
    kind: "pt_network",
    icon: ICON_NAME.BUS,
    titleKey: "fetch_features_source_pt_network",
    subtitleKey: "fetch_features_source_pt_network_hint",
  },
];

const RailRow = ({
  on,
  icon,
  title,
  subtitle,
  trailing,
  truncate,
  onClick,
}: {
  on: boolean;
  icon: ICON_NAME;
  title: string;
  subtitle?: string;
  /** Cuts the title to one line: a connection's name can be any length, GOAT's own titles wrap. */
  truncate?: boolean;
  /** At the row's end: a count, or the mark of a shared connection. */
  trailing?: ReactNode;
  onClick: () => void;
}) => {
  const theme = useTheme();
  return (
    <ButtonBase
      aria-current={on}
      onClick={onClick}
      sx={{
        justifyContent: "flex-start",
        gap: 2.5,
        p: 2,
        borderRadius: 2,
        textAlign: "left",
        // The row says which is open; only its icon carries the brand colour.
        backgroundColor: on ? theme.palette.action.selected : "transparent",
        "&:hover": {
          backgroundColor: on ? theme.palette.action.selected : theme.palette.action.hover,
        },
      }}>
      <Box
        sx={{
          width: theme.spacing(7),
          height: theme.spacing(7),
          flexShrink: 0,
          borderRadius: 2,
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          color: on ? theme.palette.primary.main : theme.palette.text.secondary,
          backgroundColor: on ? alpha(theme.palette.primary.main, 0.14) : theme.palette.action.hover,
        }}>
        <Icon iconName={icon} style={{ fontSize: ICON_SIZE.medium }} htmlColor="currentColor" />
      </Box>
      <Stack sx={{ minWidth: 0, flex: 1 }}>
        {/* As the Content page's spaces: the open row in bold. */}
        <Typography
          variant="body2"
          color="text.primary"
          fontWeight={on ? "fontWeightBold" : "fontWeightMedium"}
          noWrap={truncate}>
          {title}
        </Typography>
        {subtitle && (
          <Typography variant="caption" color="text.secondary" noWrap>
            {subtitle}
          </Typography>
        )}
      </Stack>
      {trailing}
    </ButtonBase>
  );
};

const RailSection = ({ label, children }: { label?: string; children: ReactNode }) => (
  <Stack spacing={1}>
    {label && (
      <Typography variant="caption" fontWeight="fontWeightBold" color="text.secondary" sx={{ px: 2 }}>
        {label}
      </Typography>
    )}
    {children}
  </Stack>
);

/**
 * What Connect data can open, always beside whatever the chosen one shows: the user's pinned and recently used
 * connections, all of them, a new one, then the open data GOAT provides.
 */
export const ConnectRail = ({
  view,
  onPick,
  kinds,
  connections,
  personalSpaceId,
}: {
  /** What is open; none while the dialog waits to choose. */
  view?: ConnectView;
  onPick: (view: ConnectView) => void;
  /** Only these entries, e.g. a workflow's; all when absent. */
  kinds?: ConnectView["kind"][];
  /** The user's connections; absent while they load, which shows neither Pinned, Recent nor a count. */
  connections?: Connection[];
  /** The user's personal space: a connection elsewhere names its owner under its host. */
  personalSpaceId?: string;
}) => {
  const { t } = useTranslation("common");
  const theme = useTheme();
  const allows = (kind: ConnectView["kind"]) => !kinds || kinds.includes(kind);
  const { pinned, recent } =
    connections && allows("connection") ? railSections(connections) : { pinned: [], recent: [] };
  const goatSources = GOAT_SOURCES.filter((source) => allows(source.kind));
  const ownEntries = allows("connection") || allows("all") || allows("new");
  // A connection opened from the table, or by its id, that has no row of its own leaves All connections marked.
  const openRow =
    view?.kind === "connection" && [...pinned, ...recent].some((connection) => connection.id === view.id);
  const allOn = view?.kind === "all" || (view?.kind === "connection" && !openRow);

  const connectionRow = (connection: Connection) => {
    const audience = audienceLabel(connection, t);
    return (
      <RailRow
        key={connection.id}
        on={view?.kind === "connection" && view.id === connection.id}
        icon={markFor({ kind: "connection", connectionKind: connection.kind })}
        title={connection.name}
        subtitle={connectionSubtitle(connection, personalSpaceId, t, true) || undefined}
        truncate
        trailing={
          audience && (
            <Tooltip title={audience} placement="top" disableInteractive>
              <Box
                component="span"
                role="img"
                aria-label={audience}
                sx={{ display: "inline-flex", flexShrink: 0, color: theme.palette.text.secondary }}>
                <Icon
                  iconName={ICON_NAME.USERS}
                  style={{ fontSize: ICON_SIZE.small }}
                  htmlColor="currentColor"
                />
              </Box>
            </Tooltip>
          )
        }
        onClick={() => onPick({ kind: "connection", id: connection.id })}
      />
    );
  };

  return (
    <Stack
      component="nav"
      spacing={4}
      sx={{
        width: { xs: "100%", md: theme.spacing(62) },
        flexShrink: 0,
        p: 3,
        // Pinned connections have no limit: the rail scrolls on its own rather than pushing the body away.
        overflowY: "auto",
        maxHeight: { xs: "40vh", md: "none" },
        borderRight: { md: `1px solid ${theme.palette.divider}` },
        borderBottom: { xs: `1px solid ${theme.palette.divider}`, md: "none" },
      }}>
      {pinned.length > 0 && (
        <RailSection label={t("connections_pinned")}>{pinned.map(connectionRow)}</RailSection>
      )}
      {recent.length > 0 && (
        <RailSection label={t("connections_recent")}>{recent.map(connectionRow)}</RailSection>
      )}
      {(allows("all") || allows("new")) && (
        <RailSection>
          {allows("all") && (
            <RailRow
              on={allOn}
              icon={ICON_NAME.LIST}
              title={t("connections_all")}
              trailing={
                connections && (
                  <Typography variant="caption" color="text.secondary">
                    {connections.length}
                  </Typography>
                )
              }
              onClick={() => onPick({ kind: "all" })}
            />
          )}
          {allows("new") && (
            <RailRow
              on={view?.kind === "new"}
              icon={ICON_NAME.PLUS}
              title={t("connections_new")}
              onClick={() => onPick({ kind: "new" })}
            />
          )}
        </RailSection>
      )}
      {ownEntries && goatSources.length > 0 && <Divider />}
      {goatSources.length > 0 && (
        <RailSection label={t("connect_group_goat")}>
          {goatSources.map((source) => (
            <RailRow
              key={source.kind}
              on={view?.kind === source.kind}
              icon={source.icon}
              title={t(source.titleKey)}
              subtitle={t(source.subtitleKey)}
              onClick={() => onPick({ kind: source.kind })}
            />
          ))}
        </RailSection>
      )}
    </Stack>
  );
};
