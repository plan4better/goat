import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { toast } from "react-toastify";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { Project } from "@/lib/validations/project";

import ShareWithPublicTab from "@/components/modals/share/ShareWithPublicTab";

const DISTRICTS = { id: 5, name: "Districts" };
const TREES = { id: 6, name: "Trees" };
const ROADS = { id: 7, name: "Roads" };

const api = vi.hoisted(() => ({
  unpublished: [] as Array<{ layer_project_id: number; reason: string }>,
  layers: [] as Array<Record<string, unknown>>,
  published: true,
  mutateMap: vi.fn(async () => undefined),
  publishProject: vi.fn(async () => undefined),
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, values?: Record<string, unknown>) => (values ? `${key} ${JSON.stringify(values)}` : key),
  }),
  Trans: () => null,
}));
vi.mock("react-toastify", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/i18n/utils", () => ({ useDateFnsLocale: () => undefined }));
vi.mock("@/lib/api/customDomains", () => ({
  useOrganizationDomains: () => ({ domains: [], mutate: vi.fn() }),
  assignDomainToProject: vi.fn(),
  unassignDomainFromProject: vi.fn(),
}));
vi.mock("@/lib/api/organizationAnalytics", () => ({
  useOrganizationAnalytics: () => ({ analyticsList: [], mutate: vi.fn() }),
  setProjectAnalytics: vi.fn(),
  setProjectTrackingRequireConsent: vi.fn(),
}));
vi.mock("@/lib/api/users", () => ({ useOrganization: () => ({ organization: { id: "org" } }) }));
vi.mock("@/lib/api/projects", () => ({
  usePublicProject: () => ({
    sharedProject: api.published
      ? { updated_at: new Date().toISOString(), custom_domain_id: null, analytics_id: null }
      : undefined,
    isLoading: false,
    mutate: vi.fn(async () => undefined),
  }),
  useProjectLayers: () => ({ layers: api.layers }),
  publishProject: api.publishProject,
  unpublishProject: vi.fn(),
}));
vi.mock("@/lib/api/map", () => ({
  useProjectMap: () => ({ map: { unpublished: api.unpublished }, mutate: api.mutateMap }),
}));

const project = { id: "p1", name: "Demo" } as Project;
const realClipboard = navigator.clipboard;

describe("the publish tab", () => {
  beforeEach(() => {
    api.unpublished = [];
    api.layers = [DISTRICTS, TREES, ROADS];
    api.published = true;
    api.mutateMap.mockClear();
  });

  it("the publish tab names the layers with unpublished changes", async () => {
    api.unpublished = [
      { layer_project_id: 5, reason: "edited" },
      { layer_project_id: 6, reason: "recomputed" },
    ];
    render(<ShareWithPublicTab project={project} />);
    expect(screen.getByText("unpublished_changes")).toBeInTheDocument();
    expect(screen.getByText('unpublished_reason_edited {"name":"Districts"}')).toBeInTheDocument();
    expect(screen.getByText('unpublished_reason_recomputed {"name":"Trees"}')).toBeInTheDocument();
    expect(screen.queryByText(/Roads/)).toBeNull();
    // Republishing answers the note: the map request is asked again.
    await userEvent.click(screen.getByRole("button", { name: "republish" }));
    expect(api.publishProject).toHaveBeenCalledWith("p1");
    expect(api.mutateMap).toHaveBeenCalled();
  });

  it("no note when the published map is current", () => {
    render(<ShareWithPublicTab project={project} />);
    expect(screen.queryByText("unpublished_changes")).toBeNull();
  });

  it("says so when the link could not be copied, as the other copy buttons do", async () => {
    // No Clipboard API (plain http) and, in jsdom, no `execCommand` either: no way to copy.
    Object.defineProperty(navigator, "clipboard", { value: undefined, configurable: true });
    render(<ShareWithPublicTab project={project} />);

    await userEvent.click(screen.getByRole("button", { name: "copy_link" }));

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("settings_card_copy_failed"));
    expect(screen.queryByText("copied")).toBeNull();
    Object.defineProperty(navigator, "clipboard", { value: realClipboard, configurable: true });
  });

  describe("layers from connections", () => {
    const connection = (delivery: "server" | "browser", allow_public: boolean, kind = "wms") => ({
      id: "00000000-0000-0000-0000-0000000000c1",
      name: "Aerial",
      kind,
      status: "ok",
      delivery,
      allow_public,
      trashed: false,
    });
    const linked = [
      { id: 8, name: "Aerial", connection: connection("server", false) },
      { id: 9, name: "Aerial again", connection: connection("server", false) },
      // Shown in published projects, drawn by the browser, or copied into GOAT: no warning.
      { id: 10, name: "Shared", connection: connection("server", true) },
      { id: 11, name: "Live", connection: connection("browser", false) },
      { id: 12, name: "Bus stops", connection: connection("server", false, "wfs") },
      { id: 13, name: "Elevation", connection: connection("server", false, "cog") },
    ];
    const WARNING = 'publish_connections_warning {"count":2}';

    it("publish tab warns about layers not shared for public use", () => {
      api.layers = [DISTRICTS, ...linked];
      api.unpublished = [{ layer_project_id: 5, reason: "edited" }];
      render(<ShareWithPublicTab project={project} />);
      const warning = screen.getByText(WARNING);
      expect(warning).toBeInTheDocument();
      // Beside the note on changes not yet published.
      expect(screen.getByText("unpublished_changes")).toBeInTheDocument();
    });

    it("warns above Publish to web on a private project", () => {
      api.published = false;
      api.layers = [DISTRICTS, ...linked];
      render(<ShareWithPublicTab project={project} />);
      const warning = screen.getByText(WARNING);
      const publish = screen.getByRole("button", { name: "publish_to_web" });
      expect(warning.compareDocumentPosition(publish) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    });

    it("no warning without such layers", () => {
      api.layers = [DISTRICTS, ...linked.slice(2)];
      render(<ShareWithPublicTab project={project} />);
      expect(screen.queryByText(/publish_connections_warning/)).toBeNull();
    });
  });
});
