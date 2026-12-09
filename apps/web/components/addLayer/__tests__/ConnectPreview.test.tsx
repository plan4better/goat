import { render } from "@testing-library/react";
import { useEffect } from "react";
import type { ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";

import ConnectPreview from "@/components/addLayer/ConnectPreview";

vi.mock("react-i18next", () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
vi.mock("@/hooks/catalog/useCatalogBasemapStyle", () => ({ useCatalogBasemapStyle: () => undefined }));
vi.mock("@/components/dashboard/common/DetailMapAttribution", () => ({ default: () => null }));

/** Each source the preview mounts, and the tiles and tile size each render hands it. */
const sources = vi.hoisted(() => ({ mounted: 0, tiles: [] as unknown[], sizes: [] as unknown[] }));
vi.mock("react-map-gl/maplibre", async () => {
  const { forwardRef } = await import("react");
  return {
    Map: forwardRef(function Map({ children }: { children: ReactNode }, _ref) {
      return <div>{children}</div>;
    }),
    Source: function Source({
      tiles,
      tileSize,
      children,
    }: {
      tiles?: string[];
      tileSize?: number;
      children?: ReactNode;
    }) {
      useEffect(() => {
        sources.mounted += 1;
      }, []);
      sources.tiles.push(tiles);
      sources.sizes.push(tileSize);
      return <div>{children}</div>;
    },
    Layer: () => null,
  };
});

describe("ConnectPreview", () => {
  it("keeps its source while the picks stay, so a new signed path does not reload the tiles", () => {
    sources.mounted = 0;
    sources.tiles = [];
    const view = render(
      <ConnectPreview preview={{ tiles: ["https://geoapi.example.org/p/{z}/{x}/{y}?sig=1"] }} sourceKey="a" />
    );
    view.rerender(
      <ConnectPreview preview={{ tiles: ["https://geoapi.example.org/p/{z}/{x}/{y}?sig=2"] }} sourceKey="a" />
    );
    expect(sources.mounted).toBe(1);
    expect(sources.tiles[sources.tiles.length - 1]).toEqual([
      "https://geoapi.example.org/p/{z}/{x}/{y}?sig=2",
    ]);

    // Other picks are another source.
    view.rerender(
      <ConnectPreview
        preview={{ tiles: ["https://geoapi.example.org/p/{z}/{x}/{y}?sig=3"] }}
        sourceKey="a\nb"
      />
    );
    expect(sources.mounted).toBe(2);
  });

  it("draws tiles at the size their answer names, 256 px without one", () => {
    // A WMS template asks for 512 px images; drawn at 256 px they would show at another scale.
    sources.mounted = 0;
    sources.sizes = [];
    const tiles = "https://wms.example.org/?WIDTH=512&HEIGHT=512&bbox={bbox-epsg-3857}";
    const view = render(<ConnectPreview preview={{ tiles: [tiles], tileSize: 512 }} sourceKey="a" />);
    expect(sources.sizes.at(-1)).toBe(512);
    // A source keeps the size it was made with: another size is another source.
    view.rerender(<ConnectPreview preview={{ tiles: [tiles], tileSize: 256 }} sourceKey="a" />);
    expect(sources.sizes.at(-1)).toBe(256);
    expect(sources.mounted).toBe(2);
    view.rerender(
      <ConnectPreview preview={{ tiles: ["https://t.example.org/{z}/{x}/{y}.png"] }} sourceKey="b" />
    );
    expect(sources.sizes.at(-1)).toBe(256);
  });
});
