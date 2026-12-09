// The browser as courier: when our server cannot reach a service (an intranet service the browser reaches), the
// gateway names the documents it still needs and the browser fetches them with a plain request and posts their raw
// bytes back. The browser parses nothing; the gateway's adapters read every document. A sign-in never takes this
// path: the gateway reads a service with a sign-in itself.
import { getLayerBounds, inspectService } from "@/lib/api/connections";
import type { CourierDocument, InspectRequest, InspectResult } from "@/lib/validations/connection";

/** Requests to the gateway for one answer, at most: a WMS the browser carries takes all three (its capabilities,
 * then the WFS capabilities of the same address, then the answer). */
const MAX_ROUNDS = 3;

const ACCEPT = "application/xml, text/xml, application/json, */*";

/** The longest content type the gateway takes; a longer one would refuse the whole request. */
const CONTENT_TYPE_MAX = 256;

/** Bytes encoded per step: a multiple of 3, so the pieces join without padding inside, and few enough to pass as
 * function arguments. */
const BASE64_CHUNK = 3 * 8192;

/** Standard base64 with padding, in pieces: one `String.fromCharCode` over a whole document overflows the stack. */
const base64Of = (buffer: ArrayBuffer): string => {
  const bytes = new Uint8Array(buffer);
  const pieces: string[] = [];
  for (let start = 0; start < bytes.length; start += BASE64_CHUNK) {
    pieces.push(btoa(String.fromCharCode(...bytes.subarray(start, start + BASE64_CHUNK))));
  }
  return pieces.join("");
};

/** Each document as the browser gets it: the raw bytes (a text reading would ignore the encoding the XML declares)
 * with the status, an error answer included; a request the browser could not make (CORS refusal, network) as a
 * network failure. */
export const fetchDocuments = (urls: string[]): Promise<CourierDocument[]> =>
  Promise.all(
    urls.map(async (url): Promise<CourierDocument> => {
      try {
        const response = await fetch(url, { headers: { Accept: ACCEPT }, credentials: "omit" });
        return {
          url,
          status: response.status,
          content_type: response.headers.get("content-type")?.slice(0, CONTENT_TYPE_MAX) ?? null,
          body_base64: base64Of(await response.arrayBuffer()),
        };
      } catch {
        return { url, failure: "network" };
      }
    })
  );

/** Asks the gateway, carrying the documents it names, until it answers otherwise or `MAX_ROUNDS` requests ran; the
 * last answer. Documents of earlier rounds go along in every later one. */
const withCourier = async <Answer extends { state: string; need: string[] }>(
  ask: (documents: CourierDocument[]) => Promise<Answer>,
  documents: CourierDocument[] = []
): Promise<Answer> => {
  let posted = documents;
  let answer = await ask(posted);
  for (let round = 1; answer.state === "need_documents" && round < MAX_ROUNDS; round += 1) {
    const missing = answer.need.filter((url) => !posted.some((document) => document.url === url));
    posted = [...posted, ...(await fetchDocuments(missing))];
    answer = await ask(posted);
  }
  return answer;
};

/** `inspectService`, with the browser fetching the documents our server could not. */
export const inspectWithCourier = (body: InspectRequest): Promise<InspectResult> =>
  withCourier((documents) => inspectService({ ...body, documents }), body.documents);

/** The WGS84 box of a connection layer stored without an extent, with the courier as for `inspectWithCourier`;
 * undefined when the gateway has none or refuses (the layer has an extent by now, or the caller may not read it). */
export const boundsWithCourier = async (
  layerId: string
): Promise<[number, number, number, number] | undefined> => {
  try {
    const answer = await withCourier((documents) => getLayerBounds(layerId, documents));
    return answer.state === "described" && answer.bbox ? answer.bbox : undefined;
  } catch {
    return undefined;
  }
};

/** Whether the browser itself reaches the address (a capabilities document or one tile): the delivery choice. Any
 * answer it may read counts, an error status included: a regional tile set has no tile 0/0/0, yet its 404 still
 * proves the host answers this browser. Only a request the browser cannot make (network, CORS refusal) is false.
 * The body is not downloaded. */
export const probe = async (url: string): Promise<boolean> => {
  try {
    const response = await fetch(url, { credentials: "omit" });
    response.body?.cancel().catch(() => undefined);
    return true;
  } catch {
    return false;
  }
};
