import * as http from "http";
import type { AddressInfo } from "net";
import * as zlib from "zlib";

/**
 * A protected WMS 1.3.0 for the saved connections specs: a plain Node server
 * on 127.0.0.1 that answers only a request with the right basic sign-in or
 * the right `apikey` query parameter, and 401 to everything else.
 *
 * It offers one layer, drawn as a solid colour, so a tile or a printed map
 * can be checked by its pixels. A request that carried the key gets it back
 * in the capabilities' GetMap address and legend address, as services that
 * take a key in the query do: the specs check that the key never reaches the
 * browser all the same.
 *
 * GOAT reaches it only because the stack lists 127.0.0.1 in
 * CONNECTION_PRIVATE_HOSTS: the gateway refuses private addresses otherwise,
 * and core refuses a sign-in over plain http.
 */

export const LAYER_NAME = "e2e_protected";
export const LAYER_TITLE = "E2E Protected Layer";
export const SERVICE_TITLE = "E2E Protected Service";

/** The colour every map image is painted in, opaque. */
export const LAYER_COLOR: readonly [number, number, number] = [214, 32, 160];

export type ProtectedWms = {
  /** The service address, as a person would paste it. */
  url: string;
  /** Authorised GetMap requests so far. */
  getMapCount: () => number;
  /** Authorised GetLegendGraphic requests so far. */
  legendCount: () => number;
  /** Requests answered 401 so far. */
  refusedCount: () => number;
  close: () => Promise<void>;
};

const CRC_TABLE = (() => {
  const table = new Uint32Array(256);
  for (let n = 0; n < 256; n++) {
    let c = n;
    for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    table[n] = c >>> 0;
  }
  return table;
})();

const crc32 = (bytes: Buffer): number => {
  let crc = 0xffffffff;
  for (const byte of bytes) crc = CRC_TABLE[(crc ^ byte) & 0xff] ^ (crc >>> 8);
  return (crc ^ 0xffffffff) >>> 0;
};

const chunk = (type: string, data: Buffer): Buffer => {
  const length = Buffer.alloc(4);
  length.writeUInt32BE(data.length);
  const body = Buffer.concat([Buffer.from(type, "ascii"), data]);
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(crc32(body));
  return Buffer.concat([length, body, crc]);
};

/** A PNG of one opaque colour (8 bit RGBA). */
export const solidPng = (width: number, height: number, [r, g, b]: readonly number[]): Buffer => {
  const header = Buffer.alloc(13);
  header.writeUInt32BE(width, 0);
  header.writeUInt32BE(height, 4);
  header[8] = 8; // bit depth
  header[9] = 6; // colour type RGBA
  const row = Buffer.alloc(1 + width * 4);
  for (let x = 0; x < width; x++) row.set([r, g, b, 255], 1 + x * 4);
  const pixels = Buffer.concat(Array.from({ length: height }, () => row));
  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk("IHDR", header),
    chunk("IDAT", zlib.deflateSync(pixels)),
    chunk("IEND", Buffer.alloc(0)),
  ]);
};

const escapeXml = (text: string) =>
  text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");

const capabilities = (base: string, keyQuery: string): string => {
  const getMap = escapeXml(`${base}?${keyQuery}`);
  const legend = escapeXml(
    `${base}?SERVICE=WMS&REQUEST=GetLegendGraphic&LAYER=${LAYER_NAME}&FORMAT=image/png${keyQuery ? `&${keyQuery}` : ""}`
  );
  return `<?xml version="1.0" encoding="UTF-8"?>
<WMS_Capabilities version="1.3.0" xmlns="http://www.opengis.net/wms" xmlns:xlink="http://www.w3.org/1999/xlink">
  <Service>
    <Name>WMS</Name>
    <Title>${SERVICE_TITLE}</Title>
    <OnlineResource xlink:href="${getMap}"/>
  </Service>
  <Capability>
    <Request>
      <GetCapabilities><Format>text/xml</Format><DCPType><HTTP><Get><OnlineResource xlink:href="${getMap}"/></Get></HTTP></DCPType></GetCapabilities>
      <GetMap><Format>image/png</Format><DCPType><HTTP><Get><OnlineResource xlink:href="${getMap}"/></Get></HTTP></DCPType></GetMap>
    </Request>
    <Exception><Format>XML</Format></Exception>
    <Layer>
      <Title>${SERVICE_TITLE}</Title>
      <CRS>EPSG:3857</CRS>
      <CRS>EPSG:4326</CRS>
      <EX_GeographicBoundingBox><westBoundLongitude>5.8</westBoundLongitude><eastBoundLongitude>15.1</eastBoundLongitude><southBoundLatitude>47.2</southBoundLatitude><northBoundLatitude>55.1</northBoundLatitude></EX_GeographicBoundingBox>
      <Layer queryable="0">
        <Name>${LAYER_NAME}</Name>
        <Title>${LAYER_TITLE}</Title>
        <Style><Name>default</Name><Title>Default</Title><LegendURL width="20" height="20"><Format>image/png</Format><OnlineResource xlink:type="simple" xlink:href="${legend}"/></LegendURL></Style>
      </Layer>
    </Layer>
  </Capability>
</WMS_Capabilities>
`;
};

/** Starts the service on 127.0.0.1 on a free port. */
export const startProtectedWms = async (sign: {
  username: string;
  password: string;
  apiKey: string;
}): Promise<ProtectedWms> => {
  const expectedBasic = `Basic ${Buffer.from(`${sign.username}:${sign.password}`).toString("base64")}`;
  const tile = solidPng(256, 256, LAYER_COLOR);
  const legendImage = solidPng(20, 20, LAYER_COLOR);
  let getMaps = 0;
  let legends = 0;
  let refused = 0;

  const server = http.createServer((request, response) => {
    const address = server.address() as AddressInfo;
    const base = `http://127.0.0.1:${address.port}/wms`;
    const url = new URL(request.url ?? "/", base);
    const params = new Map([...url.searchParams].map(([name, value]) => [name.toLowerCase(), value]));
    const byKey = params.get("apikey") === sign.apiKey;
    const byBasic = request.headers.authorization === expectedBasic;
    if (!byKey && !byBasic) {
      refused += 1;
      response.writeHead(401, { "WWW-Authenticate": 'Basic realm="e2e"', "Content-Type": "text/plain" });
      response.end("Unauthorized");
      return;
    }
    const service = (params.get("service") ?? "WMS").toUpperCase();
    const operation = (params.get("request") ?? "").toLowerCase();
    if (url.pathname !== "/wms" || service !== "WMS") {
      response.writeHead(404, { "Content-Type": "text/plain" });
      response.end("Not found");
      return;
    }
    const keyQuery = byKey ? `apikey=${encodeURIComponent(sign.apiKey)}` : "";
    if (operation === "getcapabilities") {
      response.writeHead(200, { "Content-Type": "text/xml; charset=utf-8" });
      response.end(capabilities(base, keyQuery));
      return;
    }
    if (operation === "getmap") {
      getMaps += 1;
      response.writeHead(200, { "Content-Type": "image/png" });
      response.end(tile);
      return;
    }
    if (operation === "getlegendgraphic") {
      legends += 1;
      response.writeHead(200, { "Content-Type": "image/png" });
      response.end(legendImage);
      return;
    }
    response.writeHead(400, { "Content-Type": "text/plain" });
    response.end("Unknown request");
  });

  await new Promise<void>((resolve, reject) => {
    server.once("error", reject);
    server.listen(0, "127.0.0.1", () => resolve());
  });
  const { port } = server.address() as AddressInfo;

  return {
    url: `http://127.0.0.1:${port}/wms`,
    getMapCount: () => getMaps,
    legendCount: () => legends,
    refusedCount: () => refused,
    close: () =>
      new Promise<void>((resolve) => {
        server.closeAllConnections();
        server.close(() => resolve());
      }),
  };
};
