import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { Connection } from "@/lib/validations/connection";

import ConnectionDeleteDialog from "@/components/addLayer/ConnectionDeleteDialog";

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
vi.mock("react-toastify", () => ({ toast: { error: vi.fn(), success: vi.fn() } }));
vi.mock("@/lib/api/content", () => ({ refreshContentFeed: vi.fn() }));
vi.mock("@/lib/api/projects", () => ({ projectLayersKey: (id: string) => [`/project/${id}/layer`] }));

/** What the usage route answers, and the calls the dialog makes. */
const api = vi.hoisted(() => ({
  usage: { usage: undefined, isLoading: true, isError: undefined } as {
    usage?: { layer_count: number; project_count: number };
    isLoading: boolean;
    isError?: unknown;
  },
  remove: vi.fn(),
  refresh: vi.fn(),
}));
vi.mock("@/lib/api/connections", () => ({
  useConnectionUsage: () => api.usage,
  deleteConnection: api.remove,
  refreshConnections: api.refresh,
}));

const CONNECTION = {
  id: "00000000-0000-4000-8000-0000000000c1",
  name: "Zoning",
  shared_with: { users: [], teams: [], organizations: [] },
} as unknown as Connection;

const confirmButton = () => screen.getByRole("button", { name: "connection_delete_confirm" });

beforeEach(() => {
  api.remove.mockReset().mockResolvedValue(undefined);
  api.refresh.mockReset().mockResolvedValue(undefined);
});

describe("ConnectionDeleteDialog", () => {
  it("cannot be confirmed while the counts load", () => {
    api.usage = { usage: undefined, isLoading: true };
    render(<ConnectionDeleteDialog connection={CONNECTION} onClose={vi.fn()} />);

    expect((confirmButton() as HTMLButtonElement).disabled).toBe(true);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("says when the counts could not be read, and still lets the owner delete", async () => {
    api.usage = { usage: undefined, isLoading: false, isError: { status: 500 } };
    const onDeleted = vi.fn();
    render(<ConnectionDeleteDialog connection={CONNECTION} onClose={vi.fn()} onDeleted={onDeleted} />);

    expect(screen.getByRole("alert").textContent).toBe("connection_delete_usage_unknown");
    expect((confirmButton() as HTMLButtonElement).disabled).toBe(false);
    await userEvent.click(confirmButton());

    expect(api.remove).toHaveBeenCalledWith(CONNECTION.id);
    expect(onDeleted).toHaveBeenCalledTimes(1);
  });

  it("names the layers and projects, then deletes", async () => {
    api.usage = { usage: { layer_count: 3, project_count: 2 }, isLoading: false };
    const onClose = vi.fn();
    const onDeleted = vi.fn();
    render(<ConnectionDeleteDialog connection={CONNECTION} onClose={onClose} onDeleted={onDeleted} />);

    expect(screen.getByText("connection_delete_body:layers=3,projects=2")).toBeInTheDocument();
    await userEvent.click(confirmButton());

    expect(api.remove).toHaveBeenCalledWith(CONNECTION.id);
    expect(onDeleted).toHaveBeenCalledTimes(1);
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("says nothing of layers when none uses it", () => {
    api.usage = { usage: { layer_count: 0, project_count: 0 }, isLoading: false };
    render(<ConnectionDeleteDialog connection={CONNECTION} onClose={vi.fn()} />);

    expect(screen.queryByText(/connection_delete_body/)).not.toBeInTheDocument();
    expect((confirmButton() as HTMLButtonElement).disabled).toBe(false);
  });
});
