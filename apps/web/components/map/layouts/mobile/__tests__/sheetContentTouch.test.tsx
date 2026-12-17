import { ThemeProvider, createTheme } from "@mui/material";
import { configureStore } from "@reduxjs/toolkit";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { Provider } from "react-redux";
import { describe, expect, it, vi } from "vitest";

import { layerReducer } from "@/lib/store/layer/slice";
import { mapReducer, setPopupInfo } from "@/lib/store/map/slice";

import MobileProjectLayout from "@/components/map/layouts/mobile/MobileProjectLayout";

/**
 * Swiper hears a finger's moves on the document. The sheet's content must let them through, or the panels no longer
 * change by a swipe, and still keep the drawer from taking the touch, or scrolling the content drags the sheet.
 */
vi.mock("swiper/react", () => ({
  Swiper: ({ children }: { children?: React.ReactNode }) => <div data-testid="panels">{children}</div>,
  SwiperSlide: ({ children }: { children?: React.ReactNode }) => <div>{children}</div>,
}));
vi.mock("@/components/builder/widgets/WidgetWrapper", () => ({
  default: () => (
    <div>
      <div>widget</div>
      <div data-testid="table" style={{ overflowX: "auto" }}>
        <span>cell</span>
      </div>
    </div>
  ),
}));
vi.mock("react-map-gl/maplibre", () => ({ useMap: () => ({ map: undefined }) }));
vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key, i18n: { language: "en" } }),
  initReactI18next: { type: "3rdParty", init: () => undefined },
}));
vi.mock("@/hooks/map/LayerStyleHooks", () => ({ useLayerStyleChange: () => ({}) }));
vi.mock("@/hooks/map/useCustomBasemapMutations", () => ({ useCustomBasemapMutations: () => ({}) }));
vi.mock("@/hooks/map/MapHooks", () => ({
  useBasemap: () => ({ translatedBaseMaps: [], activeBasemap: { value: "light", source: "standard" } }),
}));
vi.mock("@/hooks/dashboard/useDashboardLanguageOverride", () => ({ useDashboardLanguageOverride: () => undefined }));
vi.mock("@/components/map/controls/search/publicSearchLayers", () => ({ usePublicSearchSource: () => ({}) }));
vi.mock("@/components/map/controls/Attribution", () => ({ default: () => null }));
vi.mock("@/components/map/controls/Scalebar", () => ({ default: () => null }));
vi.mock("@/components/map/controls/Compass", () => ({ Compass: () => null }));
vi.mock("@/components/map/controls/CustomBasemapDialog", () => ({ CustomBasemapDialog: () => null }));
vi.mock("@/lib/validations/project", async (importOriginal) => ({
  ...(await importOriginal<object>()),
  projectSchema: { safeParse: (data: unknown) => ({ success: true, data }) },
}));

const project = {
  id: "p1",
  builder_config: { settings: {}, interface: [{ type: "panel", widgets: [{ id: "w1" }] }] },
};

const layout = () => {
  const store = configureStore({ reducer: { map: mapReducer, layers: layerReducer } });
  render(
    <Provider store={store}>
      <ThemeProvider theme={createTheme()}>
        <MobileProjectLayout project={project as never} projectLayers={[]} projectLayerGroups={[]} viewOnly />
      </ThemeProvider>
    </Provider>
  );
  return store;
};

/** A finger moving from x = 300 by `dx`; how many of its moves the document hears. */
const swipe = (target: Element, dx: number) => {
  const moved = vi.fn();
  const started = vi.fn();
  document.addEventListener("touchmove", moved);
  document.addEventListener("touchstart", started);
  fireEvent.touchStart(target, { touches: [{ clientX: 300, clientY: 500, pageX: 300, pageY: 500 }] });
  fireEvent.touchMove(target, { touches: [{ clientX: 300 + dx, clientY: 500, pageX: 300 + dx, pageY: 500 }] });
  fireEvent.touchEnd(target, { touches: [], changedTouches: [{ clientX: 300 + dx, clientY: 500 }] });
  document.removeEventListener("touchmove", moved);
  document.removeEventListener("touchstart", started);
  return { moves: moved.mock.calls.length, skippedByDrawer: started.mock.calls[0][0].defaultMuiPrevented };
};

describe("the mobile sheet's content", () => {
  it("lets a finger's moves through to Swiper and keeps them from the drawer", () => {
    layout();
    expect(swipe(screen.getByText("widget"), -100)).toEqual({ moves: 1, skippedByDrawer: true });
  });

  it("leaves a sideways swipe to a wide table until the table is at its end", () => {
    layout();
    const table = screen.getByTestId("table");
    Object.defineProperties(table, { scrollWidth: { value: 1000 }, clientWidth: { value: 300 } });
    const cell = screen.getByText("cell");
    expect(swipe(cell, -100).moves).toBe(0);
    expect(swipe(cell, 100).moves).toBe(1);
    table.scrollLeft = 700;
    expect(swipe(cell, -100).moves).toBe(1);
    expect(swipe(cell, 100).moves).toBe(0);
  });

  it("keeps the widgets while a popup is open, so a tap can set a filter", async () => {
    const store = layout();
    await act(async () => {
      store.dispatch(setPopupInfo({ title: "A", lngLat: [0, 0], layerId: "x", onClose: () => undefined } as never));
    });
    expect(screen.getByText("A")).toBeInTheDocument();
    expect(screen.getByText("widget")).toBeInTheDocument();
  });
});
