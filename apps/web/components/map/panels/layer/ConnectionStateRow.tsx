import { Button, Stack, Typography, useTheme } from "@mui/material";
import { useTranslation } from "react-i18next";

import { ICON_NAME, Icon } from "@p4b/ui/components/Icon";

import type { GatewayAccess } from "@/lib/style/layerSource";
import type { ConnectionLayerState, ConnectionSummary } from "@/lib/validations/connection";

import { MapLayerActions } from "@/types/common";

/** Why a layer drawn from a saved connection cannot be drawn. */
export type ConnectionRowState = "source_missing" | "needs_sign_in" | "no_longer_offered" | "not_public";

const LABELS: Record<ConnectionRowState, string> = {
  source_missing: "layer_state_source_missing",
  needs_sign_in: "layer_state_needs_sign_in",
  no_longer_offered: "layer_state_no_longer_offered",
  not_public: "layer_state_not_public",
};

/**
 * Why the layer cannot be drawn, if it cannot: what the layer read says, else the gateway's refusal of its signed
 * paths. The read is from before the map opened; a connection trashed or a share revoked since is only known from
 * the gateway's answer. Only a raster layer is drawn live from its connection: a WFS copy is GOAT's own data, drawn
 * whatever its connection's state.
 */
export function connectionRowState(
  layer: { type?: string | null; connection_state?: ConnectionLayerState | null },
  gateway?: GatewayAccess
): ConnectionRowState | undefined {
  if (layer.type !== "raster") return undefined;
  const stored = layer.connection_state;
  if (stored && stored !== "ok") return stored;
  const answered = gateway?.state;
  return answered && answered !== "ok" && answered !== "loading" ? answered : undefined;
}

interface ConnectionStateRowProps {
  /** The project layer's name. */
  name: string;
  state: ConnectionRowState;
  /** The connection to open; none when it is trashed or gone. */
  connectionId?: string;
  /** Offered with `connectionId`: opens the connection (where the address or sign-in can be fixed). */
  onOpenConnection?: (connectionId: string) => void;
}

/**
 * Row content for a layer whose saved connection cannot draw it: the layer's name and why, in place of its icon and
 * legend, and the way to the connection where that can be fixed. Rendered as the tree item's `contentOverride`, so
 * the row keeps its actions.
 */
export const ConnectionStateRow = ({
  name,
  state,
  connectionId,
  onOpenConnection,
}: ConnectionStateRowProps) => {
  const { t } = useTranslation("common");
  const theme = useTheme();
  return (
    <Stack direction="row" spacing={1} alignItems="center" sx={{ minWidth: 0, flex: 1 }}>
      <Icon
        iconName={ICON_NAME.CIRCLEINFO}
        style={{ fontSize: "1rem", color: theme.palette.warning.main, flexShrink: 0 }}
      />
      <Stack sx={{ minWidth: 0, flex: 1 }}>
        <Typography variant="body2" noWrap title={name}>
          {name}
        </Typography>
        <Typography variant="caption" sx={{ color: "text.secondary", lineHeight: 1.3 }}>
          {t(LABELS[state])}
        </Typography>
      </Stack>
      {connectionId && onOpenConnection && (
        <Button
          size="small"
          variant="text"
          onClick={(event) => {
            event.stopPropagation();
            onOpenConnection(connectionId);
          }}
          sx={{ flexShrink: 0, textTransform: "none" }}>
          {t("open_connection")}
        </Button>
      )}
    </Stack>
  );
};

/**
 * What the layer tree shows for a layer its connection cannot draw, as tree item fields; undefined when it can. The
 * row reads the layer and why, with no icon, legend or caption, and cannot be selected (there is nothing to style);
 * "Open connection" in edit mode, for a connection that is not trashed.
 */
export function connectionTreeItem(
  row: {
    name: string;
    type?: string | null;
    layer_id?: string | null;
    connection?: Pick<ConnectionSummary, "id" | "trashed"> | null;
    connection_state?: ConnectionLayerState | null;
  },
  gateway: GatewayAccess | undefined,
  {
    isEditMode,
    onOpenConnection,
  }: { isEditMode: boolean; onOpenConnection: (connectionId: string, layerId: string) => void }
) {
  const state = connectionRowState(row, gateway);
  if (!state) return undefined;
  const { connection } = row;
  const layerId = String(row.layer_id ?? "");
  return {
    contentOverride: (
      <ConnectionStateRow
        name={row.name}
        state={state}
        connectionId={isEditMode && connection && !connection.trashed ? connection.id : undefined}
        onOpenConnection={(id) => onOpenConnection(id, layerId)}
      />
    ),
    icon: undefined,
    legendContent: undefined,
    labelInfo: undefined,
    isSelectable: false,
  };
}

/** A row menu without "Style" for a layer its connection cannot draw: there is nothing to style. */
export function withoutStyleWhenBroken<T extends { id?: unknown }>(
  options: T[],
  row: { type?: string | null; connection_state?: ConnectionLayerState | null } | undefined,
  gateway: GatewayAccess | undefined
): T[] {
  if (!row || !connectionRowState(row, gateway)) return options;
  return options.filter((option) => option.id !== MapLayerActions.STYLE);
}
