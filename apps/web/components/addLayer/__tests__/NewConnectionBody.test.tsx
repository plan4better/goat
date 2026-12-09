import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { NewConnectionFlow } from "@/hooks/addLayer/useNewConnectionFlow";

import NewConnectionBody from "@/components/addLayer/NewConnectionBody";

/** Keys as text, with their values after a colon, so what goes into a sentence is checked too. */
vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, values?: Record<string, unknown>) => {
      const shown = Object.entries(values ?? {})
        .filter(([name]) => name !== "interpolation")
        .map(([name, value]) => `${name}=${String(value)}`);
      return shown.length ? `${key}:${shown.join(",")}` : key;
    },
  }),
}));

const flow = (form: Partial<NewConnectionFlow["form"]> = {}): NewConnectionFlow => ({
  action: { label: "connection_connect", disabled: false, run: vi.fn() },
  isBusy: false,
  reset: vi.fn(),
  form: {
    address: "",
    setAddress: vi.fn(),
    detect: vi.fn().mockResolvedValue(undefined),
    detecting: false,
    setKind: vi.fn(),
    modeChoice: false,
    name: "",
    setName: vi.fn(),
    authKind: "none",
    setAuthKind: vi.fn(),
    username: "",
    setUsername: vi.fn(),
    password: "",
    setPassword: vi.fn(),
    apiKey: "",
    setApiKey: vi.fn(),
    apiKeyIn: "query",
    setApiKeyIn: vi.fn(),
    apiKeyName: "apikey",
    setApiKeyName: vi.fn(),
    signInAvailable: true,
    signInNeedsKey: false,
    keyInAddress: false,
    needsHttps: false,
    savedIn: { spaceName: "my_content", shared: false },
    viaGateway: false,
    ...form,
  },
});

const show = (controller: NewConnectionFlow, onOpenConnection = vi.fn()) =>
  render(<NewConnectionBody controller={controller} onOpenConnection={onOpenConnection} />);

describe("NewConnectionBody, connectors", () => {
  it("groups the connectors, with only the ones that work today to pick", () => {
    const controller = flow();
    show(controller);

    const web = within(screen.getByRole("region", { name: "connection_group_web" }));
    fireEvent.click(web.getByRole("button", { name: /connection_connector_wms/ }));
    expect(controller.form.setKind).toHaveBeenCalledWith("wms");
    expect(web.getByRole("button", { name: /connection_connector_arcgis/ }).hasAttribute("disabled")).toBe(
      true
    );
    for (const group of ["connection_group_databases", "connection_group_cloud", "connection_group_files"]) {
      const tiles = within(screen.getByRole("region", { name: group })).getAllByRole("button");
      expect(tiles.every((tile) => tile.hasAttribute("disabled"))).toBe(true);
    }
  });

  it("narrows the connectors by search and by group", () => {
    show(flow());

    fireEvent.change(screen.getByRole("textbox", { name: "search" }), { target: { value: "postg" } });
    expect(screen.getByRole("button", { name: /connection_connector_postgres/ })).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "connection_group_web" })).not.toBeInTheDocument();

    fireEvent.change(screen.getByRole("textbox", { name: "search" }), { target: { value: "" } });
    fireEvent.click(screen.getByRole("button", { name: "connection_group_cloud" }));
    expect(screen.getByRole("region", { name: "connection_group_cloud" })).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "connection_group_web" })).not.toBeInTheDocument();
  });

  it("detects a pasted link, and says when it is no service it knows", () => {
    const controller = flow({
      address: "https://example.org/x",
      failure: "unrecognised",
      failureDetail: "nope",
    });
    show(controller);

    fireEvent.click(screen.getByRole("button", { name: "connection_detect" }));
    expect(controller.form.detect).toHaveBeenCalled();
    expect(screen.getByRole("alert")).toHaveTextContent(
      "connection_failure_not_a_service:type=WMS/WMTS/WFS/XYZ/COG"
    );
    expect(screen.getByRole("alert")).toHaveTextContent("connection_failure_detail:detail=nope");
  });
});

describe("NewConnectionBody, form", () => {
  const detected = { kind: "wms" as const, version: "1.3.0", title: "Geoportal", layerCount: 9 };

  it("leads back to the connectors and says what was detected", () => {
    const controller = flow({ kind: "wms", address: "https://geo.example.org/wms", detected });
    show(controller);

    expect(screen.getByText("connection_detected:type=WMS,version=1.3.0,count=9")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "connection_all_connectors" }));
    expect(controller.form.setKind).toHaveBeenCalledWith(undefined);
  });

  it("offers live or import when the server also runs a WFS", () => {
    const controller = flow({
      kind: "wms",
      detected: { ...detected, alsoWfs: { count: 4 } },
      modeChoice: true,
    });
    show(controller);

    // No version: the sentence goes on without a gap.
    expect(screen.getByText("connection_also_wfs:version=,count=4")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("radio", { name: "connection_mode_import" }));
    expect(controller.form.setKind).toHaveBeenCalledWith("wfs");
  });

  it("shows the key field and where it goes under more options", () => {
    show(flow({ kind: "xyz", authKind: "api_key" }));

    // Read off the DOM: the repo's ESLint setup takes `toHaveAttribute` for Playwright's.
    expect(screen.getByLabelText("connection_key").getAttribute("type")).toBe("password");
    expect(screen.queryByText("connection_send_as")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "connection_more_options" }));
    expect(screen.getByText("connection_send_as")).toBeInTheDocument();
    expect((screen.getByLabelText("connection_key_name") as HTMLInputElement).value).toBe("apikey");
  });

  it("says a sign-in needs a secrets key instead of offering one", () => {
    show(flow({ kind: "wms", signInAvailable: false, signInNeedsKey: true, authKind: "basic" }));

    expect(screen.getByText("connection_sign_in_needs_key")).toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "connection_sign_in" })).not.toBeInTheDocument();
    expect(screen.queryByLabelText("connection_password")).not.toBeInTheDocument();
  });

  it("says nothing of the sign-in or where it is saved while that is not known", () => {
    show(flow({ kind: "wms", signInAvailable: false, signInNeedsKey: false, savedIn: undefined }));

    expect(screen.queryByText("connection_sign_in")).not.toBeInTheDocument();
    expect(screen.queryByText("connection_sign_in_needs_key")).not.toBeInTheDocument();
    expect(screen.queryByText(/connection_saved_in/)).not.toBeInTheDocument();
  });

  it("does not point at a sign-in where none is offered when the address holds a key", () => {
    show(flow({ kind: "cog", signInAvailable: false, keyInAddress: true }));

    expect(screen.getByText("connection_key_in_address_no_sign_in")).toBeInTheDocument();
    expect(screen.queryByText("connection_key_in_address")).not.toBeInTheDocument();
  });

  it("offers no sign-in for a COG", () => {
    show(flow({ kind: "cog", signInAvailable: false }));

    expect(screen.queryByText("connection_sign_in")).not.toBeInTheDocument();
    expect(screen.queryByText("connection_sign_in_needs_key")).not.toBeInTheDocument();
  });

  it("opens the connection the user already has", () => {
    const onOpen = vi.fn();
    const duplicate = {
      id: "00000000-0000-4000-8000-0000000000e1",
    } as NewConnectionFlow["form"]["duplicate"];
    show(flow({ kind: "wms", duplicate }), onOpen);

    expect(screen.getByText("connection_duplicate")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "connection_open_it" }));
    expect(onOpen).toHaveBeenCalledWith("00000000-0000-4000-8000-0000000000e1");
  });

  it("points to a connection that is shared with the user, without holding Connect back", () => {
    const onOpen = vi.fn();
    const sharedDuplicate = {
      id: "00000000-0000-4000-8000-0000000000e2",
    } as NewConnectionFlow["form"]["sharedDuplicate"];
    show(flow({ kind: "wms", sharedDuplicate }), onOpen);

    expect(screen.getByText("connection_duplicate_shared")).toBeInTheDocument();
    expect(screen.queryByText("connection_duplicate")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "connection_open_it" }));
    expect(onOpen).toHaveBeenCalledWith("00000000-0000-4000-8000-0000000000e2");
  });

  it("says where it is saved and who can use it", () => {
    show(flow({ kind: "wms", savedIn: { spaceName: "Team A", shared: true } }));

    expect(
      screen.getByText("connection_saved_in:space=Team A connection_saved_in_shared")
    ).toBeInTheDocument();
  });

  it("warns about a key in the address and an http address with a sign-in", () => {
    show(flow({ kind: "xyz", keyInAddress: true, needsHttps: true, viaGateway: true }));

    expect(screen.getByText("connection_key_in_address")).toBeInTheDocument();
    expect(screen.getByText("connection_sign_in_needs_https")).toBeInTheDocument();
    expect(screen.getByText("connection_via_gateway")).toBeInTheDocument();
  });
});
