import { beforeEach, describe, expect, it, vi } from "vitest";

import { createLayer } from "@/lib/api/layers";

const { executeMock } = vi.hoisted(() => ({ executeMock: vi.fn() }));
vi.mock("@/lib/api/fetcher", () => ({ apiRequestAuth: vi.fn(), fetcher: vi.fn() }));
vi.mock("@/lib/api/processes", () => ({ executeProcessAsync: executeMock }));
vi.mock("swr", () => ({ default: vi.fn(() => ({})), mutate: vi.fn() }));

describe("createLayer", () => {
  beforeEach(() => {
    executeMock.mockReset();
    executeMock.mockResolvedValue({ jobID: "job-1" });
  });

  it("starts the import with the upload, the folder and the name, and no layer id", async () => {
    // processes refuses any layer id the caller cannot read, and a layer
    // that does not exist yet is one: sending one failed every upload.
    await createLayer({
      name: "Roads",
      folder_id: "folder-1",
      s3_key: "goat/users/u/imports/uploads/roads.gpkg",
      public_read: false,
    });

    expect(executeMock).toHaveBeenCalledWith("layer_import", {
      name: "Roads",
      folder_id: "folder-1",
      s3_key: "goat/users/u/imports/uploads/roads.gpkg",
    });
  });

  it("copies from a saved connection without the service's address or keys", async () => {
    // The connection holds the address and sign-in; the import names it and the feature type.
    await createLayer({
      name: "Roads",
      folder_id: "folder-1",
      public_read: false,
      connection_id: "connection-1",
      type_name: "app:roads",
      url: "https://geo.example.org/wfs",
      other_properties: { url: "https://geo.example.org/wfs", layers: ["app:roads"] },
    });

    expect(executeMock).toHaveBeenCalledWith("layer_import", {
      name: "Roads",
      folder_id: "folder-1",
      connection_id: "connection-1",
      type_name: "app:roads",
    });
  });

  it("still sends the address of an import without a connection", async () => {
    await createLayer({
      name: "Roads",
      folder_id: "folder-1",
      public_read: false,
      url: "https://geo.example.org/wfs",
      other_properties: { url: "https://geo.example.org/wfs", layers: ["app:roads"] },
    });

    expect(executeMock).toHaveBeenCalledWith("layer_import", {
      name: "Roads",
      folder_id: "folder-1",
      wfs_url: "https://geo.example.org/wfs",
      other_properties: { url: "https://geo.example.org/wfs", layers: ["app:roads"] },
    });
  });
});
