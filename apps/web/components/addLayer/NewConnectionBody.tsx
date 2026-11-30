"use client";

import LoadingButton from "@mui/lab/LoadingButton";
import {
  Alert,
  Box,
  Breadcrumbs,
  Button,
  ButtonBase,
  Chip,
  CircularProgress,
  Collapse,
  FormControlLabel,
  Link,
  Radio,
  RadioGroup,
  Stack,
  TextField,
  Typography,
  alpha,
  useTheme,
} from "@mui/material";
import type { ComponentProps, ReactNode } from "react";
import { useState } from "react";
import { useTranslation } from "react-i18next";

import { ICON_NAME, ICON_SIZE, Icon } from "@p4b/ui/components/Icon";

import { FAILURE_KEY, KIND_LABEL } from "@/lib/utils/connections";
import type { ConnectionKind } from "@/lib/validations/connection";

import type { EditConnectionExtras } from "@/hooks/addLayer/useEditConnectionFlow";
import type { NewConnectionFlow } from "@/hooks/addLayer/useNewConnectionFlow";

import LabeledField from "@/components/common/LabeledField";
import SearchField from "@/components/common/SearchField";
import SegmentedControl from "@/components/map/panels/common/SegmentedControl";
import SwitchRow from "@/components/settings/common/SwitchRow";

/** The form, with what edit mode adds to it ("Edit address and sign-in"). */
type Form = NewConnectionFlow["form"] & Partial<EditConnectionExtras>;

/** Edit mode: the connection's name leads back to its view. */
type EditMode = { connectionName: string; onBack: () => void };

type ConnectorGroup = "web" | "databases" | "cloud" | "files";

type Connector = {
  id: string;
  group: ConnectorGroup;
  nameKey: string;
  descriptionKey?: string;
  icon: ICON_NAME;
  /** What it connects; none for a connector that is coming. */
  kind?: ConnectionKind;
};

const GROUPS: { id: ConnectorGroup; labelKey: string }[] = [
  { id: "web", labelKey: "connection_group_web" },
  { id: "databases", labelKey: "connection_group_databases" },
  { id: "cloud", labelKey: "connection_group_cloud" },
  { id: "files", labelKey: "connection_group_files" },
];

const CONNECTORS: Connector[] = [
  {
    id: "wms",
    group: "web",
    nameKey: "connection_connector_wms",
    descriptionKey: "connect_service_kind_wms",
    icon: ICON_NAME.WMS,
    kind: "wms",
  },
  {
    id: "wmts",
    group: "web",
    nameKey: "connection_connector_wmts",
    descriptionKey: "connect_service_kind_wmts",
    icon: ICON_NAME.WMTS,
    kind: "wmts",
  },
  {
    id: "wfs",
    group: "web",
    nameKey: "connection_connector_wfs",
    descriptionKey: "connect_service_kind_wfs",
    icon: ICON_NAME.WFS,
    kind: "wfs",
  },
  {
    id: "xyz",
    group: "web",
    nameKey: "connection_connector_xyz",
    descriptionKey: "connect_service_kind_xyz",
    icon: ICON_NAME.XYZ,
    kind: "xyz",
  },
  {
    id: "cog",
    group: "web",
    nameKey: "connection_connector_cog",
    descriptionKey: "connect_service_kind_cog",
    icon: ICON_NAME.RASTER,
    kind: "cog",
  },
  {
    id: "arcgis",
    group: "web",
    nameKey: "connection_connector_arcgis",
    icon: ICON_NAME.GLOBE,
  },
  { id: "stac", group: "web", nameKey: "connection_connector_stac", icon: ICON_NAME.LAYERS },
  {
    id: "vector_tiles",
    group: "web",
    nameKey: "connection_connector_vector_tiles",
    icon: ICON_NAME.VECTOR_SQUARE,
  },
  { id: "postgres", group: "databases", nameKey: "connection_connector_postgres", icon: ICON_NAME.DATABASE },
  { id: "bigquery", group: "databases", nameKey: "connection_connector_bigquery", icon: ICON_NAME.DATABASE },
  {
    id: "snowflake",
    group: "databases",
    nameKey: "connection_connector_snowflake",
    icon: ICON_NAME.DATABASE,
  },
  { id: "s3", group: "cloud", nameKey: "connection_connector_s3", icon: ICON_NAME.CLOUD },
  { id: "gcs", group: "cloud", nameKey: "connection_connector_gcs", icon: ICON_NAME.CLOUD },
  { id: "file_link", group: "files", nameKey: "connection_connector_file_link", icon: ICON_NAME.FILE_LINES },
  { id: "sheets", group: "files", nameKey: "connection_connector_sheets", icon: ICON_NAME.TABLE_CELLS },
];

/** For "This address is not a {{type}} service." when no type was chosen. */
const ANY_KIND = Object.values(KIND_LABEL).join("/");

/** Values that may hold `&`, `<` or `/` (a service's text, a space's name, the kinds' list): React escapes them
 * once, i18next must not as well. */
const PLAIN = { escapeValue: false };

/** A sentence with an optional value left out: no double space, no space before a comma or a bracket. */
const tidy = (text: string) => text.replace(/\s{2,}/g, " ").replace(/\s+([,.)])/g, "$1");

const IconTile = ({ icon, dim, size = 8 }: { icon: ICON_NAME; dim?: boolean; size?: number }) => {
  const theme = useTheme();
  return (
    <Box
      sx={{
        width: theme.spacing(size),
        height: theme.spacing(size),
        flexShrink: 0,
        borderRadius: 2,
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        color: dim ? theme.palette.text.disabled : theme.palette.primary.main,
        backgroundColor: dim ? theme.palette.action.hover : alpha(theme.palette.primary.main, 0.12),
      }}>
      <Icon iconName={icon} style={{ fontSize: ICON_SIZE.large }} htmlColor="currentColor" />
    </Box>
  );
};

/** A field's label as LabeledField sets it, so every label in the form reads alike. */
const FieldLabel = ({ htmlFor, children }: { htmlFor?: string; children: ReactNode }) => (
  <Typography
    component={htmlFor ? "label" : "span"}
    htmlFor={htmlFor}
    variant="body2"
    fontWeight="fontWeightBold"
    sx={{ display: "block", mb: 1.5 }}>
    {children}
  </Typography>
);

/** A few choices under a label like the fields' beside it. */
const ChoiceField = ({
  label,
  ...control
}: { label: string } & Omit<ComponentProps<typeof SegmentedControl>, "label" | "ariaLabel">) => (
  <Box>
    <FieldLabel>{label}</FieldLabel>
    <SegmentedControl {...control} ariaLabel={label} />
  </Box>
);

/** What went wrong, with the service's own words under it. */
const FailureLine = ({ form }: { form: NewConnectionFlow["form"] }) => {
  const { t } = useTranslation("common");
  if (!form.failure) return null;
  const text =
    form.failure === "unrecognised"
      ? t("connection_failure_not_a_service", {
          type: form.kind ? KIND_LABEL[form.kind] : ANY_KIND,
          interpolation: PLAIN,
        })
      : t(FAILURE_KEY[form.failure]);
  return (
    <Stack spacing={0.5} role="alert" sx={{ mt: 2 }}>
      <Typography variant="caption" color="error">
        {text}
      </Typography>
      {form.failureDetail && (
        <Typography variant="caption" color="text.secondary" sx={{ overflowWrap: "anywhere" }}>
          {t("connection_failure_detail", { detail: form.failureDetail, interpolation: PLAIN })}
        </Typography>
      )}
    </Stack>
  );
};

const ConnectorTile = ({
  connector,
  onPick,
}: {
  connector: Connector;
  onPick: (kind: ConnectionKind) => void;
}) => {
  const { t } = useTranslation("common");
  const theme = useTheme();
  const soon = !connector.kind;
  return (
    <ButtonBase
      disabled={soon}
      onClick={() => connector.kind && onPick(connector.kind)}
      sx={{
        flexDirection: "column",
        alignItems: "stretch",
        justifyContent: "flex-start",
        gap: 2,
        p: 3,
        borderRadius: 2,
        textAlign: "left",
        border: `1px solid ${theme.palette.divider}`,
        "&:hover": { backgroundColor: theme.palette.action.hover },
        "&.Mui-disabled": { opacity: 0.6 },
      }}>
      <Stack direction="row" alignItems="center" spacing={2}>
        <IconTile icon={connector.icon} dim={soon} />
        <Box sx={{ flex: 1 }} />
        {soon && <Chip size="small" label={t("connection_soon")} />}
      </Stack>
      <Typography variant="body2" color="text.primary" fontWeight="fontWeightBold">
        {t(connector.nameKey)}
      </Typography>
      {connector.descriptionKey && (
        <Typography variant="caption" color="text.secondary">
          {t(connector.descriptionKey)}
        </Typography>
      )}
    </ButtonBase>
  );
};

/** Every connector, by group: a pasted link finds its own, or one is picked. */
const ConnectorPicker = ({ controller }: { controller: NewConnectionFlow }) => {
  const { t } = useTranslation("common");
  const theme = useTheme();
  const { form } = controller;
  const [query, setQuery] = useState("");
  const [group, setGroup] = useState<ConnectorGroup | "all">("all");
  const needle = query.trim().toLowerCase();
  const shown = CONNECTORS.filter(
    (connector) =>
      (group === "all" || connector.group === group) &&
      (!needle ||
        `${t(connector.nameKey)} ${connector.descriptionKey ? t(connector.descriptionKey) : ""}`
          .toLowerCase()
          .includes(needle))
  );

  return (
    <Stack spacing={5} sx={{ flex: 1, minHeight: 0, overflowY: "auto", px: 7, py: 5 }}>
      <Box
        component="form"
        onSubmit={(event) => {
          event.preventDefault();
          void form.detect();
        }}>
        <FieldLabel htmlFor="new-connection-link">{t("connection_paste_link")}</FieldLabel>
        <Stack direction="row" spacing={2.5}>
          <TextField
            id="new-connection-link"
            fullWidth
            size="small"
            autoFocus
            value={form.address}
            onChange={(event) => form.setAddress(event.target.value)}
            error={!!form.failure}
            inputProps={{ spellCheck: false }}
          />
          <LoadingButton
            type="submit"
            variant="contained"
            loading={form.detecting}
            disabled={!form.address.trim()}
            sx={{ flexShrink: 0 }}>
            {t("connection_detect")}
          </LoadingButton>
        </Stack>
        {form.failure ? (
          <FailureLine form={form} />
        ) : (
          <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 2 }}>
            {t("connection_detect_hint")}
          </Typography>
        )}
      </Box>

      <Stack direction="row" spacing={2} alignItems="center" flexWrap="wrap" useFlexGap>
        <Box sx={{ display: "flex", width: { xs: "100%", sm: theme.spacing(65) } }}>
          <SearchField size="field" value={query} onChange={setQuery} placeholder={t("search")} fullWidth />
        </Box>
        {[{ id: "all" as const, labelKey: "all" }, ...GROUPS].map((entry) => {
          const on = group === entry.id;
          return (
            <Chip
              key={entry.id}
              size="small"
              label={t(entry.labelKey)}
              clickable
              color={on ? "primary" : "default"}
              variant="outlined"
              aria-pressed={on}
              // Selected like a selected toggle button: primary text on a soft primary ground.
              sx={on ? { backgroundColor: alpha(theme.palette.primary.main, 0.12) } : undefined}
              onClick={() => setGroup(entry.id)}
            />
          );
        })}
      </Stack>

      {GROUPS.map((entry) => {
        const items = shown.filter((connector) => connector.group === entry.id);
        if (!items.length) return null;
        return (
          <Stack key={entry.id} component="section" spacing={2.5} aria-label={t(entry.labelKey)}>
            <Typography variant="body2" color="text.primary" fontWeight="fontWeightBold">
              {t(entry.labelKey)}
            </Typography>
            <Box
              sx={{
                display: "grid",
                gridTemplateColumns: { xs: "repeat(2, minmax(0, 1fr))", md: "repeat(4, minmax(0, 1fr))" },
                gap: 3,
              }}>
              {items.map((connector) => (
                <ConnectorTile key={connector.id} connector={connector} onPick={form.setKind} />
              ))}
            </Box>
          </Stack>
        );
      })}
    </Stack>
  );
};

const Note = ({ severity, children }: { severity: "info" | "warning"; children: ReactNode }) => (
  <Alert severity={severity} sx={{ py: 0 }}>
    {children}
  </Alert>
);

/** The sign-in: none, a user and password, or a key with where it goes. */
const SignIn = ({ form }: { form: Form }) => {
  const { t } = useTranslation("common");
  const [moreOptions, setMoreOptions] = useState(false);
  return (
    <>
      {form.authKind === "basic" && (
        <Box
          sx={{
            display: "grid",
            gridTemplateColumns: { xs: "1fr", sm: "repeat(2, minmax(0, 1fr))" },
            gap: 4,
          }}>
          <LabeledField
            id="new-connection-username"
            label={t("connection_username")}
            value={form.username}
            onChange={(event) => form.setUsername(event.target.value)}
            autoComplete="off"
          />
          <LabeledField
            id="new-connection-password"
            label={t("connection_password")}
            type="password"
            value={form.password}
            onChange={(event) => form.setPassword(event.target.value)}
            placeholder={form.passwordPlaceholder}
            autoComplete="new-password"
          />
        </Box>
      )}
      {form.authKind === "api_key" && (
        <Stack spacing={2}>
          <LabeledField
            id="new-connection-key"
            label={t("connection_key")}
            type="password"
            value={form.apiKey}
            onChange={(event) => form.setApiKey(event.target.value)}
            placeholder={form.keyPlaceholder}
            autoComplete="new-password"
          />
          <Box>
            <Button
              size="small"
              variant="text"
              aria-expanded={moreOptions}
              onClick={() => setMoreOptions((open) => !open)}
              endIcon={
                <Icon
                  iconName={moreOptions ? ICON_NAME.CHEVRON_UP : ICON_NAME.CHEVRON_DOWN}
                  style={{ fontSize: ICON_SIZE.medium }}
                  htmlColor="currentColor"
                />
              }>
              {t("connection_more_options")}
            </Button>
          </Box>
          <Collapse in={moreOptions} unmountOnExit>
            <Box
              sx={{
                display: "grid",
                gridTemplateColumns: { xs: "1fr", sm: "repeat(2, minmax(0, 1fr))" },
                gap: 4,
              }}>
              <ChoiceField
                label={t("connection_send_as")}
                value={form.apiKeyIn}
                onChange={(value) => form.setApiKeyIn(value as "query" | "header")}
                items={[
                  { value: "query", label: t("connection_send_as_query") },
                  { value: "header", label: t("connection_send_as_header") },
                ]}
              />
              <LabeledField
                id="new-connection-key-name"
                label={t("connection_key_name")}
                value={form.apiKeyName}
                onChange={(event) => form.setApiKeyName(event.target.value)}
                inputProps={{ spellCheck: false }}
              />
            </Box>
          </Collapse>
        </Stack>
      )}
    </>
  );
};

/** The chosen connector: its address, what was read from it, its name and sign-in, and where it is saved. */
const ConnectionForm = ({
  controller,
  onOpenConnection,
  edit,
}: {
  controller: NewConnectionFlow;
  onOpenConnection: (id: string) => void;
  edit?: EditMode;
}) => {
  const { t } = useTranslation("common");
  const theme = useTheme();
  const { isBusy } = controller;
  const form: Form = controller.form;
  const connector = CONNECTORS.find((entry) => entry.kind === form.kind) ?? CONNECTORS[0];
  const { detected } = form;
  // The user's own with this address, else one shared with them.
  const matching = form.duplicate ?? form.sharedDuplicate;

  return (
    <Stack
      spacing={5}
      sx={{ flex: 1, minHeight: 0, overflowY: "auto", px: 7, py: 5, maxWidth: theme.spacing(180) }}>
      <Breadcrumbs>
        <Link component="button" variant="body2" onClick={edit ? edit.onBack : () => form.setKind(undefined)}>
          {edit ? edit.connectionName : t("connection_all_connectors")}
        </Link>
        <Typography variant="body2" color="text.primary">
          {t(edit ? "connection_edit" : connector.nameKey)}
        </Typography>
      </Breadcrumbs>

      <Stack direction="row" spacing={3} alignItems="center">
        <IconTile icon={connector.icon} size={10} />
        <Box sx={{ minWidth: 0 }}>
          <Typography variant="subtitle1" fontWeight="fontWeightBold">
            {t(connector.nameKey)}
          </Typography>
          {connector.descriptionKey && (
            <Typography variant="body2" color="text.secondary">
              {t(connector.descriptionKey)}
            </Typography>
          )}
        </Box>
      </Stack>

      <Box>
        <FieldLabel htmlFor="new-connection-address">{t("connection_address")}</FieldLabel>
        <TextField
          id="new-connection-address"
          fullWidth
          size="small"
          autoFocus={!form.address}
          value={form.address}
          disabled={isBusy}
          onChange={(event) => form.setAddress(event.target.value)}
          // Reading it once typed fills in the name and shows what the address is.
          onBlur={() => {
            if (form.address.trim() && !form.detected && !form.failure && !form.detecting) void form.detect();
          }}
          onKeyDown={(event) => {
            if (event.key === "Enter") {
              event.preventDefault();
              void form.detect();
            }
          }}
          error={!!form.failure}
          inputProps={{ spellCheck: false }}
        />
        {form.detecting && (
          <Stack direction="row" spacing={1.5} alignItems="center" sx={{ mt: 2 }}>
            <CircularProgress size={theme.spacing(3)} />
          </Stack>
        )}
        {detected && !form.detecting && (
          <Stack direction="row" spacing={1.5} alignItems="center" sx={{ mt: 2, color: "primary.main" }}>
            <Icon iconName={ICON_NAME.CHECK} fontSize="inherit" htmlColor="currentColor" />
            <Typography variant="caption" color="inherit">
              {tidy(
                t("connection_detected", {
                  type: KIND_LABEL[detected.kind],
                  version: detected.version ?? "",
                  count: detected.layerCount,
                })
              )}
            </Typography>
          </Stack>
        )}
        <FailureLine form={form} />
      </Box>

      {matching && (
        // A hint, not a block: the user may still save their own, which may need its own sign-in.
        <Alert
          severity="info"
          action={
            <Button color="inherit" size="small" onClick={() => onOpenConnection(matching.id)}>
              {t("connection_open_it")}
            </Button>
          }>
          {t(form.duplicate ? "connection_duplicate" : "connection_duplicate_shared")}
        </Alert>
      )}

      {form.keyInAddress && (
        // Where no sign-in is offered (a COG, or no secrets key), the hint does not send anyone looking for one.
        <Note severity="warning">
          {t(form.signInAvailable ? "connection_key_in_address" : "connection_key_in_address_no_sign_in")}
        </Note>
      )}

      {form.modeChoice && detected?.alsoWfs && (
        <Box sx={{ border: `1px solid ${theme.palette.divider}`, borderRadius: 2, p: 3 }}>
          <Typography variant="body2" sx={{ mb: 1 }}>
            {tidy(
              t("connection_also_wfs", {
                version: detected.alsoWfs.version ?? "",
                count: detected.alsoWfs.count,
              })
            )}
          </Typography>
          <RadioGroup
            row
            value={form.kind === "wfs" ? "wfs" : "wms"}
            onChange={(event) => form.setKind(event.target.value as ConnectionKind)}>
            <FormControlLabel
              value="wms"
              control={<Radio size="small" />}
              label={t("connection_mode_live")}
            />
            <FormControlLabel
              value="wfs"
              control={<Radio size="small" />}
              label={t("connection_mode_import")}
            />
          </RadioGroup>
        </Box>
      )}

      <Box
        sx={{ display: "grid", gridTemplateColumns: { xs: "1fr", sm: "repeat(2, minmax(0, 1fr))" }, gap: 4 }}>
        <LabeledField
          id="new-connection-name"
          label={t("name")}
          value={form.name}
          onChange={(event) => form.setName(event.target.value)}
        />
        {/* A COG takes no sign-in, and while the features load nothing is known to say. */}
        {form.signInAvailable ? (
          <ChoiceField
            label={t("connection_sign_in")}
            value={form.authKind}
            onChange={(value) => form.setAuthKind(value as typeof form.authKind)}
            items={[
              { value: "none", label: t("connection_sign_in_none") },
              { value: "basic", label: t("connection_sign_in_basic") },
              { value: "api_key", label: t("connection_sign_in_api_key") },
            ]}
          />
        ) : (
          form.signInNeedsKey && (
            <Box>
              <FieldLabel>{t("connection_sign_in")}</FieldLabel>
              <Typography variant="caption" color="text.secondary">
                {t("connection_sign_in_needs_key")}
              </Typography>
            </Box>
          )
        )}
      </Box>

      {form.signInAvailable && <SignIn form={form} />}
      {form.needsHttps && <Note severity="warning">{t("connection_sign_in_needs_https")}</Note>}
      {form.newHostNeedsSignIn && <Note severity="warning">{t("connection_new_host_sign_in")}</Note>}
      {form.allowPublic !== undefined && form.setAllowPublic && (
        <SwitchRow
          id="connection-allow-public"
          label={t("connection_allow_public")}
          line={t("connection_allow_public_hint")}
          checked={form.allowPublic}
          onChange={form.setAllowPublic}
        />
      )}
      {form.viaGateway && <Note severity="info">{t("connection_via_gateway")}</Note>}

      {form.savedIn && (
        <Stack direction="row" spacing={2.5} alignItems="flex-start" sx={{ color: "text.secondary" }}>
          <Icon iconName={ICON_NAME.USERS} fontSize="inherit" htmlColor="currentColor" />
          <Typography variant="caption" color="text.secondary">
            {t("connection_saved_in", { space: form.savedIn.spaceName, interpolation: PLAIN })}
            {form.savedIn.shared && ` ${t("connection_saved_in_shared")}`}
          </Typography>
        </Stack>
      )}
    </Stack>
  );
};

/**
 * New connection: the connectors to choose from, then the chosen one's form. Connect is the frame's own action;
 * an existing connection with the same address opens through `onOpenConnection`. With `edit`, the form of a saved
 * connection ("Edit address and sign-in"), whose kind stays.
 */
const NewConnectionBody = ({
  controller,
  onOpenConnection,
  edit,
}: {
  controller: NewConnectionFlow;
  onOpenConnection: (id: string) => void;
  edit?: EditMode;
}) =>
  controller.form.kind || edit ? (
    <ConnectionForm controller={controller} onOpenConnection={onOpenConnection} edit={edit} />
  ) : (
    <ConnectorPicker controller={controller} />
  );

export default NewConnectionBody;
