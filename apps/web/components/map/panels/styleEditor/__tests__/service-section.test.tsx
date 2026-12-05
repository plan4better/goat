import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { LayerStyle } from "@/lib/style/generated/types";
import { sourceOf } from "@/lib/style/layerSource";

import { resetGatewayAccess } from "@/hooks/map/useGatewayAccess";

import { PopoverProvider } from "@/components/map/panels/styleEditor/popovers/PopoverStack";
import { LegendSection } from "@/components/map/panels/styleEditor/sections/LegendSection";
import { ServiceSection } from "@/components/map/panels/styleEditor/sections/ServiceSection";

import { choose, renderPanel } from "./renderPanel";

// A layer id makes the legend's reset ask for the dataset's style.
vi.mock("@/lib/api/map", () => ({
  useDatasetStyle: () => ({ style: undefined, error: undefined, isLoading: true }),
}));
const access = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api/connections", () => ({
  getLayerAccess: access,
  gatewayUrl: (path: string) => `https://geoapi.example.org${path}`,
}));
vi.mock("@/lib/api/fetcher", () => ({ getAccessToken: () => Promise.resolve("token") }));

const STYLES = [
  { name: "default", title: "Colors" },
  { name: "grey", title: "Grey" },
];
const service = (extra: object = {}) => ({
  kind: "wms" as const,
  url: "https://wms.example/service?LAYERS=aerial&STYLES=&BBOX={bbox-epsg-3857}",
  layers: 1,
  layerNames: ["aerial"],
  styles: STYLES,
  ...extra,
});
const setup = (data: object) =>
  renderPanel(<ServiceSection />, {
    document: { version: "1.0.0", kind: "raster", render: { type: "image" } } as LayerStyle,
    data: { service: service(data) },
  });

afterEach(() => vi.unstubAllGlobals());

describe("service section", () => {
  it("one service layer with two styles offers them; the first stays out of the style", async () => {
    const { store } = setup({});
    await choose("style_editor.service_style", "Colors", "Grey");
    expect(store.get("render.service_style")).toBe("grey");
    await choose("style_editor.service_style", "Grey", "Colors");
    expect(store.get("render.service_style")).toBeUndefined();
  });

  it("no style choice for two service layers or XYZ tiles", () => {
    const { unmount } = setup({ layers: 2, layerNames: ["a", "b"] });
    expect(screen.queryByText("style_editor.service_style")).toBeNull();
    unmount();
    setup({ kind: "xyz", layers: 1, styles: [] });
    expect(screen.queryByText("style_editor.service_style")).toBeNull();
  });

  it("a map service shows no one-option render row", () => {
    const { unmount } = setup({});
    expect(screen.getByText("style_editor.service_style")).toBeDefined();
    expect(screen.queryByText("style_editor.draw_as")).toBeNull();
    unmount();
    // Without a style choice the section has nothing to show.
    setup({ kind: "xyz", layers: 1, styles: [] });
    expect(screen.queryByText("style_editor.section_general")).toBeNull();
  });

  it("offers connection_styles and never fetches", async () => {
    const fetchSpy = vi.fn();
    vi.stubGlobal("fetch", fetchSpy);
    const source = sourceOf({
      id: 1,
      type: "raster",
      data_type: "wms",
      url: "https://wms.example/service?LAYERS=aerial&STYLES=&BBOX={bbox-epsg-3857}",
      // Stored before connections; never read again.
      other_properties: { service_styles: [{ name: "old", title: "Old" }] },
      connection_styles: STYLES.map((style) => ({ ...style, legend_url: null })),
    });
    expect(source?.kind === "wms" ? source.styles?.map((style) => style.name) : []).toEqual([
      "default",
      "grey",
    ]);

    const { store } = setup({ styles: source?.kind === "wms" ? source.styles : [] });
    await choose("style_editor.service_style", "Colors", "Grey");
    expect(store.get("render.service_style")).toBe("grey");
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it("a layer without connection_styles offers no choice and asks the service nothing", async () => {
    const fetchSpy = vi.fn();
    vi.stubGlobal("fetch", fetchSpy);
    setup({ styles: [] });
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByText("style_editor.service_style")).toBeNull();
    expect(screen.queryByText("style_editor.section_general")).toBeNull();
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it("the legend shows the chosen style's legend image", async () => {
    renderPanel(
      <PopoverProvider>
        <LegendSection />
      </PopoverProvider>,
      {
        document: {
          version: "1.0.0",
          kind: "raster",
          render: { type: "image", service_style: "grey" },
        } as LayerStyle,
        data: {
          service: service({
            legendUrl: "https://wms.example/legend-default.png",
            styles: [
              { ...STYLES[0], legend_url: "https://wms.example/legend-default.png" },
              { ...STYLES[1], legend_url: "https://wms.example/legend-grey.png" },
            ],
          }),
        },
      }
    );
    await userEvent.click(
      within(screen.getByText("style_editor.contents").parentElement as HTMLElement).getAllByRole("button")[0]
    );
    expect(screen.getByRole("img").getAttribute("src")).toBe("https://wms.example/legend-grey.png");
  });

  it("a layer drawn through GOAT shows the gateway's legend of the chosen style", async () => {
    resetGatewayAccess();
    access.mockImplementation((_id: string, { style }: { style?: string }) =>
      Promise.resolve({
        tiles: "/layers/d1/proxy/tiles/{z}/{x}/{y}?sig=s",
        legends: [`/layers/d1/proxy/legend/0?style=${style ?? ""}&sig=s`],
        expires_at: 1,
      })
    );
    renderPanel(
      <PopoverProvider>
        <LegendSection />
      </PopoverProvider>,
      {
        document: {
          version: "1.0.0",
          kind: "raster",
          render: { type: "image", service_style: "grey" },
        } as LayerStyle,
        data: {
          layerId: "d1",
          // Server delivery: no address, and offered styles without legend images.
          service: service({ url: "", styles: STYLES, server: true }),
        },
      }
    );
    await userEvent.click(
      within(screen.getByText("style_editor.contents").parentElement as HTMLElement).getAllByRole("button")[0]
    );
    await waitFor(() =>
      expect(screen.getByRole("img").getAttribute("src")).toBe(
        "https://geoapi.example.org/layers/d1/proxy/legend/0?style=grey&sig=s"
      )
    );
    expect(access).toHaveBeenCalledWith("d1", { style: "grey" });
  });
});
