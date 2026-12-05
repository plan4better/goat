import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { serviceDescriptionSchema } from "@/lib/validations/connection";

import ConnectLayerList from "@/components/addLayer/ConnectLayerList";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, values?: Record<string, unknown>) =>
      values ? `${key}:${Object.values(values).join(",")}` : key,
    i18n: { language: "en" },
  }),
}));

/** A service with `count` layers, the third one in another projection only. */
const service = (count: number) =>
  serviceDescriptionSchema.parse({
    kind: "wms",
    address: "https://geo.example.org/wms",
    title: "Geoportal",
    multiple: true,
    mode: "live",
    direct: false,
    layers: Array.from({ length: count }, (_, index) => ({
      name: `layer_${index}`,
      title: `Layer ${index}`,
      ...(index === 2 ? { refusal: { reason: "projection", crs: ["EPSG:25832"] } } : {}),
    })),
  });

/** The browser's observer, held so a test can say when the end of the list comes into view. */
const observers: { callback: IntersectionObserverCallback }[] = [];
const watchEnds = () =>
  vi.stubGlobal(
    "IntersectionObserver",
    class {
      constructor(callback: IntersectionObserverCallback) {
        observers.push({ callback });
      }
      observe() {}
      disconnect() {}
    }
  );
const reachEnd = () =>
  act(() => {
    const latest = observers[observers.length - 1];
    latest.callback([{ isIntersecting: true } as IntersectionObserverEntry], {} as IntersectionObserver);
  });

const rows = () => screen.getAllByRole("listitem");

afterEach(() => {
  vi.unstubAllGlobals();
  observers.length = 0;
});

describe("ConnectLayerList", () => {
  it("draws a long list a chunk at a time as its end comes into view", () => {
    watchEnds();
    render(<ConnectLayerList description={service(100)} selected={[]} focusedId={null} onToggle={vi.fn()} />);

    expect(rows()).toHaveLength(30);
    reachEnd();
    expect(rows()).toHaveLength(60);
    reachEnd();
    reachEnd();
    expect(rows()).toHaveLength(100);
  });

  it("searches every layer, not only those drawn, and starts again from the first chunk", () => {
    watchEnds();
    render(<ConnectLayerList description={service(100)} selected={[]} focusedId={null} onToggle={vi.fn()} />);
    reachEnd();

    fireEvent.change(screen.getByRole("textbox"), { target: { value: "layer 9" } });
    // Layer 9 and Layer 90 to 99.
    expect(rows()).toHaveLength(11);
    expect(screen.getByText("Layer 99")).toBeInTheDocument();

    fireEvent.change(screen.getByRole("textbox"), { target: { value: "" } });
    expect(rows()).toHaveLength(30);
  });

  it("draws every row where nothing says when the end comes into view", () => {
    vi.stubGlobal("IntersectionObserver", undefined);
    render(<ConnectLayerList description={service(100)} selected={[]} focusedId={null} onToggle={vi.fn()} />);

    expect(rows()).toHaveLength(100);
  });

  it("ticks what is picked, toggles a layer and greys one it cannot draw", () => {
    const onToggle = vi.fn();
    render(
      <ConnectLayerList
        description={service(5)}
        selected={["layer_1"]}
        focusedId="layer_1"
        onToggle={onToggle}
      />
    );

    const picked = within(rows()[1]).getByRole("button");
    expect(picked.getAttribute("aria-pressed")).toBe("true");
    expect(picked.getAttribute("data-focused")).toBe("true");
    fireEvent.click(within(rows()[4]).getByRole("button"));
    expect(onToggle).toHaveBeenCalledWith("layer_4");

    // Read off the DOM: the repo's ESLint setup takes `toBeDisabled` for Playwright's.
    const refused = within(rows()[2]).getByRole("button") as HTMLButtonElement;
    expect(refused.disabled).toBe(true);
    expect(within(rows()[2]).getByText("connect_service_only_crs:EPSG:25832")).toBeInTheDocument();
  });
});
