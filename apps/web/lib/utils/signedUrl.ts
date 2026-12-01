/**
 * When an S3 presigned link stops working: its signing time (`X-Amz-Date`) plus
 * its lifetime (`X-Amz-Expires`, seconds). Undefined for a link that is not
 * presigned, or whose parameters do not parse.
 */
export function signedUrlExpiry(url: string): Date | undefined {
  let params: URLSearchParams;
  try {
    params = new URL(url).searchParams;
  } catch {
    return undefined;
  }
  const signed = params.get("X-Amz-Date");
  const seconds = Number(params.get("X-Amz-Expires"));
  const match = signed?.match(/^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})Z$/);
  if (!match || !Number.isFinite(seconds)) return undefined;
  const [, y, mo, d, h, mi, s] = match.map(Number);
  return new Date(Date.UTC(y, mo - 1, d, h, mi, s) + seconds * 1000);
}

/** Whether a presigned link has expired; a link that is not presigned never does. */
export const isSignedUrlExpired = (url: string, now: Date = new Date()): boolean => {
  const expiry = signedUrlExpiry(url);
  return !!expiry && expiry.getTime() <= now.getTime();
};
