import { Stack, TextField, Typography } from "@mui/material";
import { useParams } from "next/navigation";
import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";

import { ICON_NAME } from "@p4b/ui/components/Icon";

import type { EmbedElementSchema } from "@/lib/validations/widget";

import type { SelectorItem } from "@/types/map/common";

import useLayerFields from "@/hooks/map/CommonHooks";
import { useLayerByGeomType, useLayerDatasetId } from "@/hooks/map/ToolsHooks";

import { DEFAULT_EMBED_HEIGHT } from "@/components/builder/widgets/elements/Embed";
import LayerFieldSelector from "@/components/map/common/LayerFieldSelector";
import SectionHeader from "@/components/map/panels/common/SectionHeader";
import SectionOptions from "@/components/map/panels/common/SectionOptions";
import Selector from "@/components/map/panels/common/Selector";
import TextFieldInput from "@/components/map/panels/common/TextFieldInput";

interface EmbedConfigurationProps {
  config: EmbedElementSchema;
  onChange: (config: EmbedElementSchema) => void;
}

type Setup = NonNullable<EmbedElementSchema["setup"]>;

/** The code field. It saves when left, not on every key: the code can be long. */
const HtmlField = ({
  label,
  value,
  onSave,
}: {
  label: string;
  value: string;
  onSave: (value: string) => void;
}) => {
  const [draft, setDraft] = useState(value);
  useEffect(() => setDraft(value), [value]);
  return (
    <Stack spacing={0.5}>
      <Typography variant="body2" fontWeight={600}>
        {label}
      </Typography>
      <TextField
        multiline
        minRows={6}
        maxRows={16}
        size="small"
        value={draft}
        onChange={(e) => setDraft(e.target.value)}
        onBlur={() => draft !== value && onSave(draft)}
        inputProps={{ "aria-label": label, spellCheck: false }}
        sx={{ "& textarea": { fontFamily: "monospace", fontSize: 12 } }}
      />
    </Stack>
  );
};

const EmbedConfiguration = ({ config, onChange }: EmbedConfigurationProps) => {
  const { t } = useTranslation("common");
  const { projectId } = useParams();
  const setup = (config.setup ?? {}) as Setup;
  const isDialog = setup.display === "dialog";
  const isHtml = setup.source === "html";
  const set = (patch: Partial<Setup>) => onChange({ ...config, setup: { ...setup, ...patch } });

  // The layer a filter widget works on, and the field whose selected values go into the address.
  const { filteredLayers } = useLayerByGeomType(["feature", "table"], undefined, projectId as string);
  const filterLayer = useMemo(
    () => filteredLayers.find((l) => l.value === setup.layer_project_id),
    [filteredLayers, setup.layer_project_id]
  );
  const filterDatasetId = useLayerDatasetId(filterLayer?.value as number | undefined, projectId as string);
  const { layerFields } = useLayerFields(filterDatasetId || "", undefined);
  const filterField = layerFields.find((f) => f.name === setup.filter_field);

  const sourceItems: SelectorItem[] = [
    { value: "url", label: t("embed_source_url", { defaultValue: "Web address" }) },
    { value: "html", label: t("embed_source_html", { defaultValue: "HTML code" }) },
  ];
  const displayItems: SelectorItem[] = [
    { value: "inline", label: t("embed_display_inline", { defaultValue: "In the panel" }) },
    { value: "dialog", label: t("embed_display_dialog", { defaultValue: "Button with dialog" }) },
  ];

  const text = (
    label: string,
    key: "title" | "url" | "button_label" | "dialog_title" | "link_name",
    placeholder?: string
  ) => (
    <TextFieldInput
      type="text"
      label={label}
      placeholder={placeholder}
      clearable={false}
      value={setup[key] || ""}
      onChange={(value: string) => set({ [key]: value })}
    />
  );

  return (
    <Stack direction="column" spacing={2} justifyContent="space-between">
      <SectionHeader
        active
        alwaysActive
        label={t("info")}
        icon={ICON_NAME.CIRCLEINFO}
        disableAdvanceOptions
      />
      <SectionOptions
        active
        baseOptions={
          <Stack spacing={2}>
            {text(t("title"), "title", t("add_widget_title"))}
            <Selector
              selectedItems={sourceItems.find((i) => i.value === (isHtml ? "html" : "url"))}
              setSelectedItems={(item: SelectorItem | undefined) =>
                set({ source: item?.value === "html" ? "html" : "url" })
              }
              items={sourceItems}
              label={t("embed_source", { defaultValue: "Content" })}
            />
            {isHtml ? (
              <HtmlField
                label={t("embed_source_html", { defaultValue: "HTML code" })}
                value={setup.html ?? ""}
                onSave={(html) => set({ html })}
              />
            ) : (
              text(t("embed_url", { defaultValue: "Address of the page" }), "url", "https://...")
            )}
            <Selector
              selectedItems={displayItems.find((i) => i.value === (isDialog ? "dialog" : "inline"))}
              setSelectedItems={(item: SelectorItem | undefined) =>
                set({ display: item?.value === "dialog" ? "dialog" : "inline" })
              }
              items={displayItems}
              label={t("embed_display", { defaultValue: "Display" })}
            />
            {isDialog ? (
              <>
                {text(t("embed_button_label", { defaultValue: "Button label" }), "button_label")}
                {text(t("embed_dialog_title", { defaultValue: "Dialog title" }), "dialog_title")}
                {text(
                  t("embed_link_name", { defaultValue: "Open from links to #" }),
                  "link_name",
                  "download"
                )}
              </>
            ) : (
              <TextFieldInput
                type="number"
                label={t("embed_height", { defaultValue: "Height (px)" })}
                clearable={false}
                value={String(setup.height ?? DEFAULT_EMBED_HEIGHT)}
                onChange={(value: string) => set({ height: Number(value) > 0 ? Number(value) : undefined })}
              />
            )}
          </Stack>
        }
      />
      <SectionHeader active alwaysActive label={t("filter")} icon={ICON_NAME.FILTER} disableAdvanceOptions />
      <SectionOptions
        active
        baseOptions={
          <Stack spacing={2}>
            <Selector
              selectedItems={filterLayer}
              setSelectedItems={(item: SelectorItem | undefined) =>
                set({ layer_project_id: item?.value as number | undefined, filter_field: "" })
              }
              items={filteredLayers}
              label={t("embed_filter_layer", { defaultValue: "Pass on the filter on" })}
              placeholder={t("select_layer")}
            />
            <LayerFieldSelector
              fields={layerFields}
              selectedField={filterField}
              disabled={!filterLayer}
              setSelectedField={(field) => set({ filter_field: field?.name ?? "" })}
              label={t("embed_filter_field", { defaultValue: "Field" })}
            />
          </Stack>
        }
      />
    </Stack>
  );
};

export default EmbedConfiguration;
