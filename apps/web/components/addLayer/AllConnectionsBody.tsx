"use client";

import {
  Alert,
  Box,
  Link,
  Stack,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableRow,
  Typography,
  useTheme,
} from "@mui/material";
import { formatDistance } from "date-fns";
import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { toast } from "react-toastify";

import { ICON_NAME } from "@p4b/ui/components/Icon";

import { useDateFnsLocale } from "@/i18n/utils";

import { detailOf } from "@/lib/api/apiError";
import {
  type UseConnectionsParams,
  refreshConnections,
  setConnectionPinned,
  updateConnection,
  useConnections,
} from "@/lib/api/connections";
import { useSpaces } from "@/lib/api/content";
import { KIND_LABEL, connectionSubtitle } from "@/lib/utils/connections";
import { lastRoleSegment, sharedWithNames } from "@/lib/utils/content";
import {
  type Connection,
  type ConnectionKind,
  type ConnectionStatus,
  connectionKind,
  connectionStatus,
} from "@/lib/validations/connection";

import { useDebouncedValue } from "@/hooks/dashboard/home/useDebouncedValue";

import ConnectionDeleteDialog from "@/components/addLayer/ConnectionDeleteDialog";
import { PinButton, RenameField } from "@/components/addLayer/ConnectionViewBody";
import ListToolbar, { type FilterGroup } from "@/components/common/ListToolbar";
import type { PopperMenuItem } from "@/components/common/PopperMenu";
import StatusPill, { type StatusTone } from "@/components/common/StatusPill";
import MarkBlock from "@/components/dashboard/common/MarkBlock";
import ContentKebab from "@/components/dashboard/content/ContentKebab";

type Scope = NonNullable<UseConnectionsParams["scope"]>;

const SCOPES: { id: Scope; labelKey: string }[] = [
  { id: "all", labelKey: "connection_filter_all" },
  { id: "mine", labelKey: "connection_filter_mine" },
  { id: "shared", labelKey: "connection_filter_shared" },
];

const STATUS: Record<ConnectionStatus, { labelKey: string; tone: StatusTone }> = {
  ok: { labelKey: "connection_status_ok", tone: "success" },
  failed: { labelKey: "connection_status_failed", tone: "error" },
  needs_sign_in: { labelKey: "connection_status_needs_sign_in", tone: "warning" },
  unknown: { labelKey: "connection_status_unknown", tone: "neutral" },
};

type SortKey = "name" | "last_used" | "type";

const SORTS: { value: SortKey; labelKey: string; icon: ICON_NAME }[] = [
  { value: "name", labelKey: "name", icon: ICON_NAME.SORT_ALPHA_ASC },
  { value: "last_used", labelKey: "connection_col_last_used", icon: ICON_NAME.CLOCK },
  { value: "type", labelKey: "connection_col_type", icon: ICON_NAME.LAYERS },
];

const byName = (a: Connection, b: Connection) => a.name.localeCompare(b.name);

/** The list route answers by name; the other orders are drawn from the same answer. */
const COMPARE: Record<SortKey, (a: Connection, b: Connection) => number> = {
  name: byName,
  // The latest first, a connection never used after every used one.
  last_used: (a, b) => (b.last_used_at ?? "").localeCompare(a.last_used_at ?? "") || byName(a, b),
  type: (a, b) => KIND_LABEL[a.kind].localeCompare(KIND_LABEL[b.kind]) || byName(a, b),
};

/** How many of the listed connections hold each value, as a filter choice's count. */
const countBy = <K extends string>(connections: Connection[], key: (connection: Connection) => K) => {
  const counts = new Map<K, number>();
  for (const connection of connections) counts.set(key(connection), (counts.get(key(connection)) ?? 0) + 1);
  return counts;
};

/** How long the search settles before the list is asked again. */
const SEARCH_DEBOUNCE_MS = 300;

/** Columns that give way on a narrow screen. */
const WIDE_ONLY = { display: { xs: "none", md: "table-cell" } };

/** The column labels as GOAT's other lists set them: small, bold and muted, on the dialog's own surface. */
const HEAD_SX = {
  "& .MuiTableCell-head": {
    typography: "caption",
    fontWeight: "fontWeightBold",
    color: "text.secondary",
    backgroundColor: "background.paper",
  },
};

/**
 * Every connection the user can use, as a table: name and host (and its owner when it is not the user's own), type,
 * audience, status and last use, a pin and a menu with what the user's role allows. Search and the owner filter
 * ask the list route; the type and status filters and the sort narrow and order its answer. The line above the
 * table counts the connections that are not working.
 */
const AllConnectionsBody = ({
  projectId,
  onOpen,
  onEdit,
  onShare,
  canShare,
}: {
  /** The project the dialog is open in, whose layer list a delete reads again. */
  projectId?: string;
  onOpen: (id: string) => void;
  /** "Edit address and sign-in". */
  onEdit: (id: string) => void;
  /** Shown in the menu only when given, and only to an owner or editor. */
  onShare?: (connection: Connection) => void;
  /** Whether a connection's menu offers Share beyond the role: every one an owner or editor holds when absent. */
  canShare?: (connection: Connection) => boolean;
}) => {
  const { t } = useTranslation("common");
  const theme = useTheme();
  const dateLocale = useDateFnsLocale();
  const [scope, setScope] = useState<Scope>("all");
  const [search, setSearch] = useState("");
  const query = useDebouncedValue(search.trim(), SEARCH_DEBOUNCE_MS);
  // All, without a search, is the rail's own request: both share one answer.
  const { connections, failing, isLoading } = useConnections({
    scope: scope === "all" ? undefined : scope,
    search: query || undefined,
  });
  const [kinds, setKinds] = useState<ConnectionKind[]>([]);
  const [statuses, setStatuses] = useState<ConnectionStatus[]>([]);
  const [sort, setSort] = useState<SortKey>("name");
  const shown = useMemo(
    () =>
      connections
        .filter(
          (connection) =>
            (!kinds.length || kinds.includes(connection.kind)) &&
            (!statuses.length || statuses.includes(connection.status))
        )
        .sort(COMPARE[sort]),
    [connections, kinds, statuses, sort]
  );
  const kindCounts = countBy(connections, (connection) => connection.kind);
  const statusCounts = countBy(connections, (connection) => connection.status);
  const filters: FilterGroup[] = [
    {
      id: "owner",
      label: t("owner"),
      options: SCOPES.map((entry) => ({ value: entry.id, label: t(entry.labelKey) })),
      value: scope,
      neutral: "all",
      onChange: (value) => setScope(value as Scope),
    },
    {
      id: "type",
      label: t("connection_col_type"),
      multiple: true,
      options: connectionKind.options.map((kind) => ({
        value: kind,
        label: KIND_LABEL[kind],
        count: kindCounts.get(kind) ?? 0,
      })),
      value: kinds,
      onChange: (value) => setKinds(value as ConnectionKind[]),
    },
    {
      id: "status",
      label: t("connection_col_status"),
      multiple: true,
      options: connectionStatus.options.map((status) => ({
        value: status,
        label: t(STATUS[status].labelKey),
        count: statusCounts.get(status) ?? 0,
      })),
      value: statuses,
      onChange: (value) => setStatuses(value as ConnectionStatus[]),
    },
  ];
  const { spaces } = useSpaces();
  const personalSpaceId = spaces.find((space) => space.kind === "personal")?.id;
  const [renaming, setRenaming] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<Connection | null>(null);

  const rename = async (connection: Connection, value?: string) => {
    setRenaming(null);
    const next = value?.trim();
    if (!next || next === connection.name) return;
    try {
      await updateConnection(connection.id, { name: next });
      void refreshConnections();
    } catch (error) {
      toast.error(detailOf(error) ?? t("error"));
    }
  };

  const togglePinned = async (connection: Connection) => {
    try {
      await setConnectionPinned(connection.id, !connection.pinned);
      void refreshConnections();
    } catch (error) {
      toast.error(detailOf(error) ?? t("error"));
    }
  };

  const menuItems = (connection: Connection): PopperMenuItem[] => {
    const role = lastRoleSegment(connection.my_role ?? "");
    const canEdit = role === "owner" || role === "editor";
    const shareable = canEdit && !!onShare && (canShare?.(connection) ?? true);
    return [
      ...(canEdit ? [{ id: "rename", label: t("rename"), icon: ICON_NAME.EDIT }] : []),
      ...(shareable ? [{ id: "share", label: t("share"), icon: ICON_NAME.SHARE }] : []),
      ...(canEdit ? [{ id: "edit", label: t("connection_edit"), icon: ICON_NAME.EDITPEN }] : []),
      ...(role === "owner"
        ? [{ id: "delete", label: t("delete"), icon: ICON_NAME.TRASH, color: theme.palette.error.main }]
        : []),
    ];
  };

  const select = (connection: Connection, item: PopperMenuItem) => {
    if (item.id === "rename") setRenaming(connection.id);
    else if (item.id === "share") onShare?.(connection);
    else if (item.id === "edit") onEdit(connection.id);
    else if (item.id === "delete") setDeleting(connection);
  };

  return (
    <Stack sx={{ flex: 1, minHeight: 0 }}>
      <Stack spacing={3} sx={{ px: 6, pt: 5, pb: 3 }}>
        <ListToolbar
          search={{ value: search, onChange: setSearch, placeholder: t("connection_search"), size: "field" }}
          filters={filters}
          sort={{
            value: sort,
            options: SORTS.map((entry) => ({
              value: entry.value,
              label: t(entry.labelKey),
              icon: entry.icon,
            })),
            onChange: (value) => setSort(value as SortKey),
          }}
        />
        {failing > 0 && (
          <Alert severity="warning" sx={{ py: 0 }}>
            {t("connection_failing_summary", { count: failing })}
          </Alert>
        )}
      </Stack>

      <TableContainer sx={{ flex: 1, minHeight: 0, px: 3, pb: 3 }}>
        <Table size="small" stickyHeader aria-label={t("connections_all")}>
          <TableHead sx={HEAD_SX}>
            <TableRow>
              <TableCell>{t("name")}</TableCell>
              <TableCell>{t("connection_col_type")}</TableCell>
              <TableCell sx={WIDE_ONLY}>{t("connection_col_shared")}</TableCell>
              <TableCell>{t("connection_col_status")}</TableCell>
              <TableCell sx={WIDE_ONLY}>{t("connection_col_last_used")}</TableCell>
              <TableCell padding="checkbox" />
              <TableCell padding="checkbox" />
            </TableRow>
          </TableHead>
          <TableBody>
            {shown.map((connection) => {
              const status = STATUS[connection.status];
              const subtitle = connectionSubtitle(connection, personalSpaceId, t);
              return (
                <TableRow key={connection.id} hover>
                  <TableCell sx={{ maxWidth: theme.spacing(80) }}>
                    <Stack direction="row" spacing={3} alignItems="center" sx={{ minWidth: 0 }}>
                      <MarkBlock kind="connection" connectionKind={connection.kind} />
                      <Box sx={{ minWidth: 0 }}>
                        {renaming === connection.id ? (
                          <RenameField
                            name={connection.name}
                            onDone={(value) => void rename(connection, value)}
                          />
                        ) : (
                          // The name opens the connection, as a row's name opens its item on the Content page: in
                          // the text colour, underlined on hover.
                          <Link
                            component="button"
                            variant="body2"
                            color="text.primary"
                            fontWeight="fontWeightBold"
                            onClick={() => onOpen(connection.id)}
                            sx={{
                              display: "block",
                              maxWidth: "100%",
                              textAlign: "left",
                              overflowWrap: "anywhere",
                            }}>
                            {connection.name}
                          </Link>
                        )}
                        {subtitle && (
                          <Typography variant="caption" color="text.secondary" component="div" noWrap>
                            {subtitle}
                          </Typography>
                        )}
                      </Box>
                    </Stack>
                  </TableCell>
                  <TableCell>
                    <Typography variant="body2" color="text.secondary">
                      {KIND_LABEL[connection.kind]}
                    </Typography>
                  </TableCell>
                  <TableCell sx={WIDE_ONLY}>
                    <Typography variant="body2" color="text.secondary">
                      {sharedWithNames(connection).join(", ")}
                    </Typography>
                  </TableCell>
                  <TableCell>
                    <StatusPill tone={status.tone}>{t(status.labelKey)}</StatusPill>
                  </TableCell>
                  <TableCell sx={WIDE_ONLY}>
                    <Typography variant="body2" color="text.secondary" noWrap>
                      {connection.last_used_at
                        ? formatDistance(new Date(connection.last_used_at), new Date(), {
                            addSuffix: true,
                            locale: dateLocale,
                          })
                        : t("never")}
                    </Typography>
                  </TableCell>
                  <TableCell padding="checkbox">
                    <PinButton pinned={connection.pinned} onToggle={() => void togglePinned(connection)} />
                  </TableCell>
                  <TableCell padding="checkbox">
                    <ContentKebab
                      items={menuItems(connection)}
                      onSelect={(item) => select(connection, item)}
                    />
                  </TableCell>
                </TableRow>
              );
            })}
          </TableBody>
        </Table>
        {!isLoading && shown.length === 0 && (
          <Typography variant="body2" color="text.secondary" sx={{ px: 3, py: 5 }}>
            {t("no_results")}
          </Typography>
        )}
      </TableContainer>

      {deleting && (
        <ConnectionDeleteDialog
          connection={deleting}
          projectId={projectId}
          onClose={() => setDeleting(null)}
        />
      )}
    </Stack>
  );
};

export default AllConnectionsBody;
