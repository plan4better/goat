import { render, screen, within } from "@testing-library/react";
import { createElement } from "react";
import { describe, expect, it, vi } from "vitest";

import { ICON_NAME, Icon } from "@p4b/ui/components/Icon";

import type { Connection, ConnectionKind } from "@/lib/validations/connection";

import type { NewConnectionFlow } from "@/hooks/addLayer/useNewConnectionFlow";

import { ConnectRail } from "@/components/addLayer/ConnectPicker";
import NewConnectionBody from "@/components/addLayer/NewConnectionBody";
import { ADD_LAYER_SOURCES, sourcesFor } from "@/components/addLayer/sources";

vi.mock("react-i18next", () => ({ useTranslation: () => ({ t: (key: string) => key }) }));

/**
 * The registry decides which entries a menu offers. Worth pinning because getting it wrong
 * is invisible in one host and broken in another: the datasets page has no project, so a
 * source that adds to one must not appear there.
 */
describe("sourcesFor", () => {
  it("offers every source inside a project", () => {
    expect(sourcesFor({ hasProject: true }).map((s) => s.id)).toEqual([
      "upload",
      "explorer",
      "catalog",
      "create",
      "connect",
    ]);
  });

  it("drops project-only sources without one", () => {
    const ids = sourcesFor({ hasProject: false }).map((s) => s.id);
    // Connecting a service or fetching for a drawn area needs only a folder; GOAT's open
    // data is reached through Connect data, so the menu never lists it.
    expect(ids).toEqual(["upload", "connect"]);
    // The three left out are exactly those that add a layer to a project.
    expect(ADD_LAYER_SOURCES.filter((s) => s.needsProject).map((s) => s.id)).toEqual([
      "explorer",
      "catalog",
      "create",
    ]);
  });

  it("pins the datasets shelf's own entry", () => {
    // Sized like the catalog picker — a spaces rail beside a grid of cards —
    // and laying out its own edges, so the dialog must not pad it.
    expect(ADD_LAYER_SOURCES.find((s) => s.id === "explorer")).toEqual({
      id: "explorer",
      labelKey: "my_datasets",
      group: "existing",
      icon: ICON_NAME.DATABASE,
      needsProject: true,
      wide: true,
      width: "min(1360px, 94vw)",
    });
  });

  it("keeps a label key for every source", () => {
    for (const source of ADD_LAYER_SOURCES) {
      expect(source.labelKey).toMatch(/^[a-z_]+$/);
    }
  });
});

/**
 * The service and connector glyphs as agreed in the design: each a viewBox and its paths, the first drawn
 * solid, the second at 0.55 and the third at 0.3. Glyphs the design takes from Font Awesome unchanged are
 * not copied here: they follow the installed Font Awesome (`fontAwesomeNames`).
 */
type Glyph = { vb: string; d: string[] };

const CANVAS = {
  wms: {
    vb: "0 0 24 24",
    d: [
      "M4.1 3.5H19.9A2.6 2.6 0 0 1 22.5 6.1V17.9A2.6 2.6 0 0 1 19.9 20.5H4.1A2.6 2.6 0 0 1 1.5 17.9V6.1A2.6 2.6 0 0 1 4.1 3.5ZM4.5 5.4A1.1 1.1 0 0 0 3.4 6.5V17.5A1.1 1.1 0 0 0 4.5 18.6H19.5A1.1 1.1 0 0 0 20.6 17.5V6.5A1.1 1.1 0 0 0 19.5 5.4ZM6.3 9.6A1.9 1.9 0 1 1 10.1 9.6A1.9 1.9 0 1 1 6.3 9.6Z",
      "M3.4 18.6L9.6 11.6L13.4 15.4L15.9 12.9L20.6 17.6V18.6Z",
    ],
  },
  wfs: {
    vb: "0 0 24 24",
    d: [
      "M2.4 6H4.8A1.2 1.2 0 0 1 6 7.2V9.6A1.2 1.2 0 0 1 4.8 10.8H2.4A1.2 1.2 0 0 1 1.2 9.6V7.2A1.2 1.2 0 0 1 2.4 6ZM11.2 0.4H13.6A1.2 1.2 0 0 1 14.8 1.6V4A1.2 1.2 0 0 1 13.6 5.2H11.2A1.2 1.2 0 0 1 10 4V1.6A1.2 1.2 0 0 1 11.2 0.4ZM19.8 6.6H22.2A1.2 1.2 0 0 1 23.4 7.8V10.2A1.2 1.2 0 0 1 22.2 11.4H19.8A1.2 1.2 0 0 1 18.6 10.2V7.8A1.2 1.2 0 0 1 19.8 6.6ZM16.6 18.4H19A1.2 1.2 0 0 1 20.2 19.6V22A1.2 1.2 0 0 1 19 23.2H16.6A1.2 1.2 0 0 1 15.4 22V19.6A1.2 1.2 0 0 1 16.6 18.4ZM4.2 17H6.6A1.2 1.2 0 0 1 7.8 18.2V20.6A1.2 1.2 0 0 1 6.6 21.8H4.2A1.2 1.2 0 0 1 3 20.6V18.2A1.2 1.2 0 0 1 4.2 17Z",
      "M3.6 8.4L12.4 2.8L21 9L17.8 20.8L5.4 19.4Z",
    ],
  },
  xyz: {
    vb: "0 0 24 24",
    d: [
      "M3.75 1.75H9.35A2 2 0 0 1 11.35 3.75V9.35A2 2 0 0 1 9.35 11.35H3.75A2 2 0 0 1 1.75 9.35V3.75A2 2 0 0 1 3.75 1.75ZM14.65 12.65H20.25A2 2 0 0 1 22.25 14.65V20.25A2 2 0 0 1 20.25 22.25H14.65A2 2 0 0 1 12.65 20.25V14.65A2 2 0 0 1 14.65 12.65Z",
      "M14.65 1.75H20.25A2 2 0 0 1 22.25 3.75V9.35A2 2 0 0 1 20.25 11.35H14.65A2 2 0 0 1 12.65 9.35V3.75A2 2 0 0 1 14.65 1.75ZM3.75 12.65H9.35A2 2 0 0 1 11.35 14.65V20.25A2 2 0 0 1 9.35 22.25H3.75A2 2 0 0 1 1.75 20.25V14.65A2 2 0 0 1 3.75 12.65Z",
    ],
  },
  raster: {
    vb: "0 0 24 24",
    d: [
      "M 2.10 0.75 h 4.20 a 1.35 1.35 0 0 1 1.35 1.35 v 4.20 a 1.35 1.35 0 0 1 -1.35 1.35 h -4.20 a 1.35 1.35 0 0 1 -1.35 -1.35 v -4.20 a 1.35 1.35 0 0 1 1.35 -1.35 Z M 9.90 8.55 h 4.20 a 1.35 1.35 0 0 1 1.35 1.35 v 4.20 a 1.35 1.35 0 0 1 -1.35 1.35 h -4.20 a 1.35 1.35 0 0 1 -1.35 -1.35 v -4.20 a 1.35 1.35 0 0 1 1.35 -1.35 Z M 17.70 16.35 h 4.20 a 1.35 1.35 0 0 1 1.35 1.35 v 4.20 a 1.35 1.35 0 0 1 -1.35 1.35 h -4.20 a 1.35 1.35 0 0 1 -1.35 -1.35 v -4.20 a 1.35 1.35 0 0 1 1.35 -1.35 Z",
      "M 9.90 0.75 h 4.20 a 1.35 1.35 0 0 1 1.35 1.35 v 4.20 a 1.35 1.35 0 0 1 -1.35 1.35 h -4.20 a 1.35 1.35 0 0 1 -1.35 -1.35 v -4.20 a 1.35 1.35 0 0 1 1.35 -1.35 Z M 2.10 8.55 h 4.20 a 1.35 1.35 0 0 1 1.35 1.35 v 4.20 a 1.35 1.35 0 0 1 -1.35 1.35 h -4.20 a 1.35 1.35 0 0 1 -1.35 -1.35 v -4.20 a 1.35 1.35 0 0 1 1.35 -1.35 Z M 17.70 8.55 h 4.20 a 1.35 1.35 0 0 1 1.35 1.35 v 4.20 a 1.35 1.35 0 0 1 -1.35 1.35 h -4.20 a 1.35 1.35 0 0 1 -1.35 -1.35 v -4.20 a 1.35 1.35 0 0 1 1.35 -1.35 Z M 9.90 16.35 h 4.20 a 1.35 1.35 0 0 1 1.35 1.35 v 4.20 a 1.35 1.35 0 0 1 -1.35 1.35 h -4.20 a 1.35 1.35 0 0 1 -1.35 -1.35 v -4.20 a 1.35 1.35 0 0 1 1.35 -1.35 Z",
      "M 17.70 0.75 h 4.20 a 1.35 1.35 0 0 1 1.35 1.35 v 4.20 a 1.35 1.35 0 0 1 -1.35 1.35 h -4.20 a 1.35 1.35 0 0 1 -1.35 -1.35 v -4.20 a 1.35 1.35 0 0 1 1.35 -1.35 Z M 2.10 16.35 h 4.20 a 1.35 1.35 0 0 1 1.35 1.35 v 4.20 a 1.35 1.35 0 0 1 -1.35 1.35 h -4.20 a 1.35 1.35 0 0 1 -1.35 -1.35 v -4.20 a 1.35 1.35 0 0 1 1.35 -1.35 Z",
    ],
  },
  network: {
    vb: "0 0 24 24",
    d: [
      "M1.3 4.6A2.9 2.9 0 1 1 7.1 4.6A2.9 2.9 0 1 1 1.3 4.6ZM16.7 6.2A2.9 2.9 0 1 1 22.5 6.2A2.9 2.9 0 1 1 16.7 6.2ZM8.7 12.4A2.9 2.9 0 1 1 14.5 12.4A2.9 2.9 0 1 1 8.7 12.4ZM1.5 19.6A2.9 2.9 0 1 1 7.3 19.6A2.9 2.9 0 1 1 1.5 19.6ZM16.9 19.2A2.9 2.9 0 1 1 22.7 19.2A2.9 2.9 0 1 1 16.9 19.2Z",
      "M3.26 5.49L10.66 13.29L12.54 11.51L5.14 3.71ZM18.8 5.17L10.8 11.37L12.4 13.43L20.4 7.23ZM10.68 11.48L3.48 18.68L5.32 20.52L12.52 13.32ZM10.77 13.4L18.97 20.2L20.63 18.2L12.43 11.4Z",
      "M4.09 5.69L19.49 7.29L19.71 5.11L4.31 3.51ZM18.5 6.22L18.7 19.22L20.9 19.18L20.7 6.18Z",
    ],
  },
  osm: {
    vb: "0 0 24 24",
    d: [
      "M7.3 10.5A5.2 5.2 0 1 1 17.7 10.5A5.2 5.2 0 1 1 7.3 10.5ZM9.1 10.5A3.4 3.4 0 1 0 15.9 10.5A3.4 3.4 0 1 0 9.1 10.5ZM15.6 14.9L17 13.5L22.4 18.9A1 1 0 0 1 22.4 20.3L21.7 21A1 1 0 0 1 20.3 21L14.9 15.6Z",
      "M1.5 5.5L7.5 3.5V18.5L1.5 20.5Z M16.5 5.5L22.5 3.5V14.2L16.5 8.2Z",
      "M7.5 3.5L16.5 5.5V8.2L13.4 11.3 9 15.7V18.8L7.5 18.5Z",
    ],
  },
  overture: {
    vb: "0 0 24 24",
    d: [
      "M6.4 6.6A5.6 5.6 0 1 1 17.6 6.6A5.6 5.6 0 1 1 6.4 6.6ZM8.1 6.6A3.9 3.9 0 1 0 15.9 6.6A3.9 3.9 0 1 0 8.1 6.6ZM12 1.4A2.3 5.2 0 1 1 12 11.8A2.3 5.2 0 1 1 12 1.4ZM12 2.5A0.9 4.1 0 1 0 12 10.7A0.9 4.1 0 1 0 12 2.5ZM7.5 5.85H16.5A0.5 0.5 0 0 1 17 6.35V6.85A0.5 0.5 0 0 1 16.5 7.35H7.5A0.5 0.5 0 0 1 7 6.85V6.35A0.5 0.5 0 0 1 7.5 5.85Z",
      "M12 12.6L22.6 16.4L12 20.2L1.4 16.4Z",
      "M1.4 19.2L3.9 18.3L12 21.2L20.1 18.3L22.6 19.2L12 23Z",
    ],
  },
} satisfies Record<string, Glyph>;

const STRENGTHS = [1, 0.55, 0.3];

/** What an svg draws: its viewBox, and each path with the strength it is filled at. */
const drawing = (svg: Element | null) => ({
  viewBox: svg?.getAttribute("viewBox"),
  paths: [...(svg?.querySelectorAll("path") ?? [])].map((path) => ({
    d: path.getAttribute("d"),
    strength: Number(path.getAttribute("fill-opacity") ?? 1),
  })),
});

const expected = (glyph: Glyph) => ({
  viewBox: glyph.vb,
  paths: glyph.d.map((d, i) => ({ d, strength: STRENGTHS[i] })),
});

const iconDrawing = (iconName: ICON_NAME) =>
  drawing(render(createElement(Icon, { iconName })).container.querySelector("svg"));

describe("connector and service icons", () => {
  const byName: [string, ICON_NAME, Glyph][] = [
    ["WMS", ICON_NAME.WMS, CANVAS.wms],
    ["WFS", ICON_NAME.WFS, CANVAS.wfs],
    ["XYZ", ICON_NAME.XYZ, CANVAS.xyz],
    // Tiles from a WMTS look like any other tiles.
    ["WMTS", ICON_NAME.WMTS, CANVAS.xyz],
    ["RASTER", ICON_NAME.RASTER, CANVAS.raster],
    ["ROAD_NETWORK", ICON_NAME.ROAD_NETWORK, CANVAS.network],
    ["OSM", ICON_NAME.OSM, CANVAS.osm],
    ["OVERTURE", ICON_NAME.OVERTURE, CANVAS.overture],
  ];

  it.each(byName)("draws ICON_NAME.%s as the design does", (_, iconName, glyph) => {
    expect(iconDrawing(iconName)).toEqual(expected(glyph));
  });

  /** Databases, clouds, files, sheets, the globe, the layer stack and vector tiles: Font Awesome glyphs. */
  const fontAwesomeNames: [string, ICON_NAME][] = [
    ["DATABASE", ICON_NAME.DATABASE],
    ["CLOUD", ICON_NAME.CLOUD],
    ["FILE_LINES", ICON_NAME.FILE_LINES],
    ["TABLE_CELLS", ICON_NAME.TABLE_CELLS],
    ["GLOBE", ICON_NAME.GLOBE],
    ["LAYERS", ICON_NAME.LAYERS],
    ["VECTOR_SQUARE", ICON_NAME.VECTOR_SQUARE],
  ];

  it.each(fontAwesomeNames)("draws ICON_NAME.%s with a defined glyph", (_, iconName) => {
    const { viewBox, paths } = iconDrawing(iconName);
    expect(viewBox).toMatch(/^0 0 \d+ \d+$/);
    expect(paths.length).toBeGreaterThan(0);
    expect(paths.every((path) => !!path.d)).toBe(true);
  });

  it("gives the connector tiles the service icons, and every coming one an icon too", () => {
    const controller = {
      form: {
        address: "",
        setAddress: vi.fn(),
        detect: vi.fn(),
        detecting: false,
        setKind: vi.fn(),
      },
    } as unknown as NewConnectionFlow; // The picker reads only these.
    render(createElement(NewConnectionBody, { controller, onOpenConnection: vi.fn() }));

    const tileIcon = (nameKey: string) =>
      screen.getByRole("button", { name: new RegExp(`${nameKey}\\b`) }).querySelector("svg");
    const live: [string, Glyph][] = [
      ["connection_connector_wms", CANVAS.wms],
      ["connection_connector_wmts", CANVAS.xyz],
      ["connection_connector_wfs", CANVAS.wfs],
      ["connection_connector_xyz", CANVAS.xyz],
      ["connection_connector_cog", CANVAS.raster],
    ];
    for (const [nameKey, glyph] of live) {
      expect(drawing(tileIcon(nameKey)), nameKey).toEqual(expected(glyph));
    }

    const coming = screen
      .getAllByRole("region")
      .flatMap((group) => within(group).getAllByRole("button"))
      .filter((tile) => tile.hasAttribute("disabled"));
    expect(coming.length).toBeGreaterThan(0);
    for (const tile of coming) {
      const { paths } = drawing(tile.querySelector("svg"));
      expect(paths.length, tile.textContent ?? "").toBeGreaterThan(0);
      expect(paths.every((path) => !!path.d)).toBe(true);
    }
  });

  it("gives the rail's connections and GOAT's open data their icons", () => {
    const connection = (kind: ConnectionKind): Connection => ({
      id: `connection-${kind}`,
      name: `Service ${kind}`,
      kind,
      url: `https://maps.example.org/${kind}`,
      config: {},
      delivery: "browser",
      auth_kind: "none",
      allow_public: false,
      restricted: false,
      status: "ok",
      described_at: null,
      shared_with: { teams: [], organizations: [], users: [] },
      pinned: true,
      last_used_at: null,
      host: "maps.example.org",
    });
    const kinds: [ConnectionKind, Glyph][] = [
      ["wms", CANVAS.wms],
      ["wmts", CANVAS.xyz],
      ["wfs", CANVAS.wfs],
      ["xyz", CANVAS.xyz],
      ["cog", CANVAS.raster],
    ];
    render(
      createElement(ConnectRail, {
        onPick: vi.fn(),
        connections: kinds.map(([kind]) => connection(kind)),
      })
    );

    const rowIcon = (title: RegExp) => screen.getByRole("button", { name: title }).querySelector("svg");
    for (const [kind, glyph] of kinds) {
      expect(drawing(rowIcon(new RegExp(`^Service ${kind}\\b`))), kind).toEqual(expected(glyph));
    }
    const goat: [string, Glyph][] = [
      ["fetch_features_source_osm", CANVAS.osm],
      ["fetch_features_source_overture", CANVAS.overture],
      ["fetch_features_source_street_network", CANVAS.network],
    ];
    for (const [titleKey, glyph] of goat) {
      expect(drawing(rowIcon(new RegExp(`^${titleKey}\\b`))), titleKey).toEqual(expected(glyph));
    }
  });
});
