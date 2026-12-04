import { useMemo } from "react";
import useSWR, { type SWRConfiguration, mutate as mutateCache } from "swr";

import { apiRequestAuth, fetcher } from "@/lib/api/fetcher";
import { LAYERS_API_BASE_URL } from "@/lib/api/layers";
import { type Job, executeProcessAsync } from "@/lib/api/processes";
import type { Layer } from "@/lib/validations/layer";

export const BUNDLES_API_BASE_URL = new URL("api/v2/bundle", process.env.NEXT_PUBLIC_API_URL).href;

export interface BundleImportRequest {
  s3_key: string;
  folder_id: string;
  name: string;
  description?: string;
  /** Street network bundle to link as a dependency (PT networks). */
  street_network_bundle_id?: string;
  /** If uploading from within a project, add the bundle to it once imported. */
  project_id?: string;
}

export interface BundleRead {
  id: string;
  name: string;
  folder_id: string;
  bundle_type: string;
  status: string;
  /** The bundle's derived artifacts and their build state. */
  artifacts?: BundleArtifact[];
  /** Whether the artifacts are built from the member layers. Gates filtering
   *  and rebuilding, both of which have to produce artifacts from layers —
   *  false for GTFS, whose feed is not kept. Resolved from the bundle type's
   *  spec server-side, so it flips on its own when a type gains support. */
  artifacts_from_layers?: boolean;
  supports_filtered_copy?: boolean;
  description?: string | null;
  thumbnail_url?: string;
  created_at?: string;
  updated_at?: string;
  owned_by?: { id: string; firstname: string; lastname: string; avatar?: string | null } | null;
  /** Dataset-level provenance, as one document. Importers fill what the source
   *  states; licence, attribution and lineage are authored by the owner. */
  dataset_metadata?: BundleDatasetMetadata | null;
}

export interface BundleDatasetMetadata {
  lineage?: string | null;
  geographical_code?: string | null;
  distributor_name?: string | null;
  distributor_email?: string | null;
  distribution_url?: string | null;
  license?: string | null;
  attribution?: string | null;
  data_reference_year?: number | null;
}

export interface BundleArtifact {
  kind: string;
  /** Where it stands: ready, building, outdated or failed. Derived server-side
   *  from the build outcome and the revisions, so the rule lives in one place. */
  state: "ready" | "building" | "outdated" | "failed";
  /** What the last build attempt did — the raw fact `state` is derived from. */
  build_status: "building" | "complete" | "failed";
  /** The bundle revision this artifact was built from; null if never built. */
  revision?: number | null;
  size?: number | null;
  /** What the build recorded about its own output — a PT timetable's
   *  `service_start` / `service_days`, which bound a date offered against it.
   *  Free-form by design, so read defensively. */
  properties?: Record<string, unknown> | null;
  updated_at?: string | null;
}

export interface BundleMember {
  layer_id: string;
  role: string | null;
  name?: string | null;
  type?: string | null;
  feature_layer_geometry_type?: string | null;
  /** Resolved from the bundle type's spec: may this member's features be edited. */
  editable?: boolean;
}

export interface BundleForLayer {
  bundle_id: string;
  bundle_type: string;
  role: string | null;
  editable: boolean;
  /** Sent back as base_revision on save, so a concurrent change is refused. */
  layers_revision: number;
}

export interface BundleDependency {
  dependency_kind: string;
  depends_on_bundle_id: string;
  depends_on_name: string;
  depends_on_type: string;
}

export interface BundleImportResponse {
  bundle: BundleRead;
  /** Windmill job id for the background ingest; poll for status. */
  job_id: string | null;
}

/**
 * A bundle type the upload flow can recognise from a file. Adding a new
 * type (OSM, PBF, …) is a new entry here — the upload UI stays generic. The
 * backend independently re-infers and validates the type from the file, so this
 * is only for routing the upload and showing the detected type.
 */
export interface BundleTypeDef {
  /** Type id, matching the backend's BundleTypeName. */
  type: string;
  /** i18n key for the type's display name (e.g. "pt_network_gtfs"). */
  labelKey: string;
  /** Short format label for the "supported formats" hint. */
  uploadHint: string;
  /** Whether an uploaded file is this bundle type. May read the file: an XPlan
   *  plan is a `.gml` or a `.zip` like any other, and only its content tells. */
  matches: (file: File) => boolean | Promise<boolean>;
  /** Whether the upload must name a street network bundle to link. Follows the
   *  type's own required dependency: a GTFS feed's stop-to-street linkage is
   *  computed against a street network. */
  requiresStreetNetwork?: boolean;
  /** i18n key for what the upload screen explains about this type: what the
   *  one file becomes, and why it asks for what it asks for. Per type, since
   *  no two of them import the same way. */
  uploadNoteKey?: string;
  /** Largest file this type accepts, in MiB. Mirrors the type's
   *  `max_upload_bytes` on the backend, which refuses a larger upload anyway;
   *  checked here so nobody uploads a file only to have it refused. */
  maxSizeMiB?: number;
  /** Formats a bundle of this type downloads as (i18n keys of their labels).
   *  Set only where the backend registers an exporter for the type
   *  (`goatlib.bundles.exporters`): a type without one has no download. */
  exportFormats?: string[];
}

/** How much of a `.gml` is read to tell an XPlan plan from other GML: the
 *  namespace is declared on the root element, in the first lines. */
const XPLAN_SNIFF_BYTES = 65536;

/** The XPlanGML namespace as a file declares it, with or without a prefix, in
 *  either quotes. A declaration, not the bare address, which another GML may
 *  mention in a comment. Same rule as the backend's `XPlanImporter.matches_source`. */
const XPLAN_NAMESPACE = /xmlns(?::[\w.-]+)?\s*=\s*["']http:\/\/www\.xplanung\.de\/xplangml\/\d+\/\d+["']/;

/** The name of the plan object (`BP_Plan`, `FP_Plan`, ...), not of a Bereich before it. */
const XPLAN_PLAN_NAME =
  /<(?:[\w.-]+:)?\w+_Plan\b[^>]*>[\s\S]*?<(?:[\w.-]+:)?name>([^<]+)<\/(?:[\w.-]+:)?name>/;

/** The start of an XML file as text, in the encoding its declaration names: older
 *  exports are ISO-8859-1, whose umlauts are not UTF-8. */
const decodeXml = (bytes: ArrayBuffer): string => {
  const declared = /<\?xml[^>]*encoding\s*=\s*["']([\w.:-]+)["']/.exec(
    new TextDecoder("latin1").decode(bytes.slice(0, 200))
  );
  try {
    return new TextDecoder(declared?.[1] ?? "utf-8").decode(bytes);
  } catch {
    return new TextDecoder().decode(bytes);
  }
};

const XML_ENTITIES: Record<string, string> = { amp: "&", lt: "<", gt: ">", quot: '"', apos: "'" };

const unescapeXml = (text: string): string =>
  text.replace(/&(#x[\da-f]+|#\d+|\w+);/gi, (entity, code: string) => {
    if (code[0] !== "#") return XML_ENTITIES[code] ?? entity;
    const hex = code[1].toLowerCase() === "x";
    return String.fromCodePoint(parseInt(code.slice(hex ? 2 : 1), hex ? 16 : 10));
  });

/** Whether a file is an XPlan plan, and the plan's name when the start of the
 *  file holds it, to suggest as the bundle's name. A file that cannot be read is
 *  no plan here (its upload then fails with a message of its own), and a name
 *  that cannot be decoded is no suggestion. */
export const sniffXPlan = async (file: File): Promise<{ isXPlan: boolean; planName: string | null }> => {
  let head: string;
  try {
    head = decodeXml(await file.slice(0, XPLAN_SNIFF_BYTES).arrayBuffer());
  } catch {
    return { isXPlan: false, planName: null };
  }
  if (!XPLAN_NAMESPACE.test(head)) return { isXPlan: false, planName: null };
  const name = XPLAN_PLAN_NAME.exec(head);
  try {
    return { isXPlan: true, planName: name ? unescapeXml(name[1]).trim() : null };
  } catch {
    return { isXPlan: true, planName: null };
  }
};

/** How much of the end of a ZIP is read for its directory: a plan's archive holds a handful of members. */
const ZIP_DIRECTORY_BYTES = 262144;
const ZIP_END_OF_DIRECTORY = 0x06054b50;
const ZIP_DIRECTORY_ENTRY = 0x02014b50;

/** The names of a ZIP archive's members, from the directory at its end: no member is read or unpacked. Empty for a
 *  file that is no ZIP, that cannot be read, or whose directory is larger than what is read here. */
export const zipMemberNames = async (file: File): Promise<string[]> => {
  let tail: DataView;
  try {
    tail = new DataView(await file.slice(Math.max(0, file.size - ZIP_DIRECTORY_BYTES)).arrayBuffer());
  } catch {
    return [];
  }
  // The record that ends the directory, searched from the end: a comment may follow it.
  let end = tail.byteLength - 22;
  while (end >= 0 && tail.getUint32(end, true) !== ZIP_END_OF_DIRECTORY) end -= 1;
  if (end < 0) return [];
  const names: string[] = [];
  const decoder = new TextDecoder();
  // The directory's place in the file, as a place in what was read.
  let at = tail.getUint32(end + 16, true) - (file.size - tail.byteLength);
  for (let n = tail.getUint16(end + 10, true); n > 0 && at >= 0 && at + 46 <= end; n -= 1) {
    if (tail.getUint32(at, true) !== ZIP_DIRECTORY_ENTRY) break;
    const nameLength = tail.getUint16(at + 28, true);
    names.push(decoder.decode(new Uint8Array(tail.buffer, tail.byteOffset + at + 46, nameLength)));
    at += 46 + nameLength + tail.getUint16(at + 30, true) + tail.getUint16(at + 32, true);
  }
  return names;
};

/** The plan in a plan's archive (XPlanArchiv). Same rule as the backend's `XPlanImporter.matches_source`. */
const XPLAN_ARCHIVE_PLAN = "xplan.gml";

/** Whether a ZIP is a plan's archive: it holds the plan as `xplan.gml`. Its content is the backend's to check. */
const isXPlanArchive = async (file: File): Promise<boolean> =>
  (await zipMemberNames(file)).some((name) => name.split("/").pop()?.toLowerCase() === XPLAN_ARCHIVE_PLAN);

export const BUNDLE_TYPES: BundleTypeDef[] = [
  {
    type: "pt_network_gtfs",
    labelKey: "pt_network_gtfs",
    uploadHint: "GTFS (gtfs.zip)",
    matches: (file) => {
      const name = file.name.toLowerCase();
      return name.endsWith(".zip") && name.includes("gtfs");
    },
    requiresStreetNetwork: true,
    uploadNoteKey: "bundle_upload_note_pt_network_gtfs",
    // The timetable is built from the whole feed at once.
    maxSizeMiB: 200,
    exportFormats: ["gtfs"],
  },
  {
    type: "street_network",
    labelKey: "street_network",
    uploadHint: "Overture (overture.zip)",
    // Name-based only. The backend additionally sniffs the archive for
    // segments/connectors GeoParquet, so a differently-named zip is still
    // accepted through the API — but the UI can't see inside the file, so from
    // here the name has to say "overture".
    matches: (file) => {
      const name = file.name.toLowerCase();
      return name.endsWith(".zip") && name.includes("overture");
    },
  },
  {
    type: "xplan",
    labelKey: "xplan",
    uploadHint: "XPlanGML (.gml, .zip)",
    uploadNoteKey: "bundle_upload_note_xplan",
    matches: async (file) => {
      const name = file.name.toLowerCase();
      if (name.endsWith(".zip")) return isXPlanArchive(file);
      return name.endsWith(".gml") && (await sniffXPlan(file)).isXPlan;
    },
  },
];

/**
 * Detect which bundle type an uploaded file is, or null when it's a
 * plain single-layer dataset.
 */
export const detectBundleType = async (file: File | null | undefined): Promise<BundleTypeDef | null> => {
  if (!file) return null;
  for (const type of BUNDLE_TYPES) {
    if (await type.matches(file)) return type;
  }
  return null;
};

/**
 * True when a content tile is a bundle rather than a layer. The layer
 * listing endpoint tags bundle items with `content_type: "bundle"`.
 */
export const isBundleTile = (item: unknown): boolean =>
  !!item && typeof item === "object" && (item as { content_type?: string }).content_type === "bundle";

export const requestBundleImport = async (req: BundleImportRequest): Promise<BundleImportResponse> => {
  const response = await apiRequestAuth(`${BUNDLES_API_BASE_URL}/import`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(req),
  });

  if (!response.ok) {
    const errorText = await response.text();
    throw new Error(`Bundle import failed: ${errorText}`);
  }

  return (await response.json()) as BundleImportResponse;
};

/** Delete a bundle and all its member layers (owner only). */
export const deleteBundle = async (bundleId: string): Promise<void> => {
  const response = await apiRequestAuth(`${BUNDLES_API_BASE_URL}/${bundleId}`, {
    method: "DELETE",
  });
  if (!response.ok) {
    const errorText = await response.text();
    throw new Error(`Bundle delete failed: ${errorText}`);
  }
};

/** Update a bundle (e.g. move to another folder). Owner only. */
export const updateBundle = async (
  bundleId: string,
  payload: Partial<Omit<BundleRead, "id" | "bundle_type" | "status" | "owned_by">>
): Promise<BundleRead> => {
  const response = await apiRequestAuth(`${BUNDLES_API_BASE_URL}/${bundleId}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!response.ok) {
    const errorText = await response.text();
    throw new Error(`Bundle update failed: ${errorText}`);
  }
  return (await response.json()) as BundleRead;
};

// --- Sharing (grant-based, same model as folders) --------------------------

export type BundleGranteeType = "team" | "organization";
export type BundleRole = "bundle-viewer" | "bundle-editor";

export interface BundleGrant {
  grantee_type: BundleGranteeType;
  grantee_id: string;
  grantee_name: string;
  role: BundleRole;
}

export interface BundleGrantsResponse {
  grants: BundleGrant[];
}

/** List bundles the user can access. Optionally restrict by `bundleType` and/or
 *  to bundles with a ready artifact of `artifactKind` (e.g. "pt_network_gtfs" +
 *  "pt_network_graph" for routable PT bundles). */
export const useBundles = (opts?: {
  bundleType?: string;
  artifactKind?: string;
  /** Skip the request entirely — for a selector that only some files need. */
  enabled?: boolean;
}) => {
  const params = new URLSearchParams();
  if (opts?.bundleType) params.set("bundle_type", opts.bundleType);
  if (opts?.artifactKind) params.set("artifact_kind", opts.artifactKind);
  const qs = params.toString();
  return useSWR<BundleRead[]>(
    opts?.enabled === false ? null : `${BUNDLES_API_BASE_URL}${qs ? `?${qs}` : ""}`,
    fetcher
  );
};

/** Fetch a single bundle for its detail page. */
export const useBundle = (bundleId: string | null, config?: SWRConfiguration<BundleRead>) => {
  const { data, isLoading, error, mutate } = useSWR<BundleRead>(
    bundleId ? `${BUNDLES_API_BASE_URL}/${bundleId}` : null,
    fetcher,
    config
  );
  return { bundle: data, isLoading, isError: !!error, mutate };
};

/** Member layers of a bundle, each with its spec role. */
export const useBundleLayers = (bundleId: string | null) => {
  const { data, isLoading, error } = useSWR<BundleMember[]>(
    bundleId ? `${BUNDLES_API_BASE_URL}/${bundleId}/layers` : null,
    fetcher
  );
  return { members: data, isLoading, isError: !!error };
};

/**
 * The member layers themselves, for drawing a bundle on a map.
 *
 * `useBundleLayers` answers with ids and roles; a map needs each layer's
 * extent and styling. There is no endpoint that takes a list, and a hook
 * cannot be called once per member, so they are fetched together into one SWR
 * entry — the same shape `useBundleMemberGates` uses for the same reason. A
 * member that cannot be read is left out rather than failing the map: a bundle
 * mid-import has rows whose layers are not there yet.
 *
 * Only the members a map can draw. A GTFS feed is mostly tables — agency,
 * calendar, trips — and fetching those to discard them is five wasted requests
 * every time a bundle is opened. The listing already says which is which.
 */
export const useBundleMemberLayers = (members: BundleMember[] | undefined) => {
  const layerIds = useMemo(
    () =>
      (members ?? [])
        .filter((member) => member.type === "feature" || member.type === "raster")
        .map((member) => member.layer_id)
        .sort(),
    [members]
  );

  const { data, isLoading } = useSWR<Layer[]>(
    layerIds.length ? ["bundle-member-layers", ...layerIds] : null,
    async () => {
      const settled = await Promise.all(
        layerIds.map(async (id) => {
          const response = await apiRequestAuth(`${LAYERS_API_BASE_URL}/${id}`);
          return response.ok ? ((await response.json()) as Layer) : null;
        })
      );
      return settled.filter((layer): layer is Layer => !!layer);
    }
  );

  return { memberLayers: data, isLoading };
};

/** The bundle a layer belongs to, or undefined for an ordinary layer.
 *
 *  A plain layer is the common case, so a 404 is an answer rather than an
 *  error — it means "not a member".
 *
 *  `isMembershipUnresolved` separates the two things an absent bundle can
 *  mean. A 404 answers the question; a failed request leaves it unanswered,
 *  and a caller that treats the second as "ordinary layer" sends a member's
 *  edits to an endpoint that refuses them. */
export const useBundleForLayer = (layerId: string | null) => {
  const { data, isLoading, error, mutate } = useSWR<BundleForLayer | null>(
    layerId ? `${BUNDLES_API_BASE_URL}/by-layer/${layerId}` : null,
    async (url: string) => {
      const response = await apiRequestAuth(url);
      if (response.status === 404) return null;
      if (!response.ok) throw new Error("Failed to resolve the layer's bundle");
      return response.json();
    }
  );
  return {
    bundleForLayer: data ?? undefined,
    isLoading,
    isMembershipUnresolved: !!layerId && !!error,
    mutate,
  };
};

/** Other bundles this bundle depends on (e.g. a GTFS feed's street network). */
export const useBundleDependencies = (bundleId: string | null) => {
  const { data, isLoading, error } = useSWR<BundleDependency[]>(
    bundleId ? `${BUNDLES_API_BASE_URL}/${bundleId}/dependencies` : null,
    fetcher
  );
  return { dependencies: data, isLoading, isError: !!error };
};

/** Fetch the grants (team/org access) on a bundle. Owner only. */
export const useBundleGrants = (bundleId: string | null) =>
  useSWR<BundleGrantsResponse>(bundleId ? `${BUNDLES_API_BASE_URL}/${bundleId}/share` : null, fetcher);

/** Grant (or update) a team/org's access to a bundle. */
export const shareBundleGrant = async (
  bundleId: string,
  payload: {
    grantee_type: BundleGranteeType;
    grantee_id: string;
    role: BundleRole;
  }
): Promise<BundleGrantsResponse> => {
  const response = await apiRequestAuth(`${BUNDLES_API_BASE_URL}/${bundleId}/share`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!response.ok) {
    throw new Error("Failed to share bundle");
  }
  return response.json();
};

/** Revoke a team/org's access to a bundle. */
export const deleteBundleGrant = async (
  bundleId: string,
  granteeType: string,
  granteeId: string
): Promise<void> => {
  const response = await apiRequestAuth(
    `${BUNDLES_API_BASE_URL}/${bundleId}/share/${granteeType}/${granteeId}`,
    { method: "DELETE" }
  );
  if (!response.ok && response.status !== 204) {
    throw new Error("Failed to remove bundle access");
  }
};

/** The formats a bundle of this type downloads as; empty when it has no download. */
export const bundleExportFormats = (bundleType: string): string[] =>
  BUNDLE_TYPES.find((def) => def.type === bundleType)?.exportFormats ?? [];

/** Queue the job that writes a bundle out in its source format.
 *
 *  The upload is not kept, so the file is written from the bundle's layers as
 *  they are saved now. The job's result carries the download link. */
export const exportBundle = async (bundleId: string): Promise<Job> =>
  executeProcessAsync("bundle_export", { source_bundle_id: bundleId });

/** Where a bundle's row finds the build job its Update button just queued.
 *
 *  Kept in the client: the job marks the artifacts building only once its
 *  build is done, so until then the job itself is what says a build is on. */
export const bundleBuildJobKey = (bundleId: string) => `bundle-build-job/${bundleId}`;

export const trackBundleBuild = (bundleId: string, jobId: string | null) =>
  mutateCache(bundleBuildJobKey(bundleId), jobId, { revalidate: false });
