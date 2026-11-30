"use client";

// A map service layer (spec 9.8): it sends finished pictures, so it draws as an image, in one of the styles the
// service offers; with no style to choose the section shows nothing. The styles are the layer's connection's (stored
// when the layer was added); a layer without a connection offers none, and the service is never asked.
import { useMemo } from "react";
import { useTranslation } from "react-i18next";

import { useGatewayAccess } from "@/hooks/map/useGatewayAccess";

import { useEditor, useStyleData, useStyleValue } from "@/components/map/panels/styleEditor/context";
import { ChoiceRow, PanelSection } from "@/components/map/panels/styleEditor/rows";

type Service = NonNullable<ReturnType<typeof useStyleData>["service"]>;

const LEGEND_KEY = "service-legend";

/** The legend image of the style the layer draws in (spec 9.8), else the layer's legend image. A layer drawn through
 * GOAT shows the gateway's legend, asked for with the chosen style (the map's own entry when it is the same style). */
export function useServiceLegendUrl(): string | undefined {
  const { service, layerId } = useStyleData();
  const chosen = useStyleValue<unknown>("render.service_style");
  const styleName = typeof chosen === "string" ? chosen : undefined;
  const server = service?.server === true;
  const kind = service?.kind;
  const asked = useMemo(
    () =>
      server && kind
        ? [
            {
              key: LEGEND_KEY,
              layerId,
              connection: { delivery: "server" as const, kind },
              serviceStyle: styleName,
            },
          ]
        : [],
    [server, kind, layerId, styleName]
  );
  const gateway = useGatewayAccess(asked)[LEGEND_KEY];
  if (server) return gateway?.legends[0];
  const style = styleName ? service?.styles.find((s) => s.name === styleName) : undefined;
  return style?.legend_url ?? service?.legendUrl;
}

export function ServiceSection() {
  const { service } = useStyleData();
  if (!service) return null;
  return <ServiceRows service={service} />;
}

function ServiceRows({ service }: { service: Service }) {
  const { t } = useTranslation("common");
  const store = useEditor();
  const { styles } = service;
  const chosen = useStyleValue<unknown>("render.service_style");
  // WMS lists one style per layer: the choice is offered for a layer of one service layer (spec 9.8).
  const choice = service.kind === "wms" && service.layers === 1 && styles.length > 1;
  if (!choice) return null;
  return (
    <PanelSection title={t("style_editor.section_general")}>
      <ChoiceRow<string>
        label={t("style_editor.service_style")}
        value={typeof chosen === "string" ? chosen : styles[0].name}
        options={styles.map((style) => ({ value: style.name, label: style.title || style.name }))}
        onChange={(name) => store.set("render.service_style", name === styles[0].name ? undefined : name)}
      />
    </PanelSection>
  );
}
