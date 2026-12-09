/** A refused API request: its HTTP status and, when core sent one as text, its `detail`. A request validation error
 * (a 422) has no text `detail`; the messages of its value checks are its `reasons`. */
export class ApiError extends Error {
  constructor(
    public readonly status: number,
    public readonly detail?: string,
    public readonly reasons: string[] = []
  ) {
    super(detail ?? `HTTP ${status}`);
    this.name = "ApiError";
  }
}

/** The messages of a validation error's value checks (pydantic's `value_error`), without its "Value error, " prefix:
 * what a validator says about a value, never which field is missing or of the wrong type. */
const valueErrorsOf = (detail: unknown): string[] =>
  Array.isArray(detail)
    ? detail.flatMap((item) =>
        item?.type === "value_error" && typeof item.msg === "string"
          ? [item.msg.replace(/^Value error, /, "")]
          : []
      )
    : [];

/** The error of a response that is not ok, for `throw await apiErrorOf(response)`. */
export const apiErrorOf = async (response: Response): Promise<ApiError> => {
  let detail: string | undefined;
  let reasons: string[] = [];
  try {
    const body = await response.json();
    if (typeof body?.detail === "string") detail = body.detail;
    reasons = valueErrorsOf(body?.detail);
  } catch {
    // No JSON body (a proxy's 502 page): the status says enough.
  }
  return new ApiError(response.status, detail, reasons);
};

type Loose = { status?: unknown; detail?: unknown; info?: { detail?: unknown }; reasons?: unknown };

/** The HTTP status of an ApiError or of an SWR fetcher error (`lib/api/fetcher.ts`). */
export const statusOf = (error: unknown): number | undefined => {
  const status = (error as Loose | null)?.status;
  return typeof status === "number" ? status : undefined;
};

/** For SWR's `shouldRetryOnError`: a request the server refused (4xx) is not
 * asked again unchanged, while a server error or a dropped connection is.
 * 408 and 429 are 4xx too and are not retried either, on purpose: SWR's
 * retries come within seconds, which is what a rate limit asks a client not to
 * do, and a timed-out request is asked again anyway on the next change, focus
 * or reconnect. */
export const retryUnlessRefused = (error: unknown): boolean => {
  const status = statusOf(error);
  return status === undefined || status < 400 || status >= 500;
};

/** The value checks' messages of an ApiError's validation error (`ApiError.reasons`); none for any other error. */
export const reasonsOf = (error: unknown): string[] => {
  const reasons = (error as Loose | null)?.reasons;
  return Array.isArray(reasons)
    ? reasons.filter((reason): reason is string => typeof reason === "string")
    : [];
};

/** Core's `detail` text of an ApiError, a fetcher error or a thrown JSON body. */
export const detailOf = (error: unknown): string | undefined => {
  const loose = error as Loose | null;
  const detail = loose?.detail ?? loose?.info?.detail;
  return typeof detail === "string" ? detail : undefined;
};
