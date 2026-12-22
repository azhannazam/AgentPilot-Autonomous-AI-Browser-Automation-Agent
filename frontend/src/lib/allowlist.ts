/**
 * Client-side preview of the backend allow-list check (backend/app/agent/policy.py), used only to
 * give instant feedback in the New Task form. The server re-checks every URL; it is authoritative.
 */

function splitHostPort(value: string): { host: string; port: number | null } {
  const v = value.toLowerCase();
  if (v.startsWith("[")) {
    const end = v.indexOf("]");
    const rest = v.slice(end + 1);
    return { host: v.slice(1, end), port: rest.startsWith(":") ? Number(rest.slice(1)) : null };
  }
  const [host, port] = v.split(":");
  return { host, port: port ? Number(port) : null };
}

function isPrivateLiteral(host: string): boolean {
  return (
    host === "localhost" ||
    /^127\./.test(host) ||
    /^10\./.test(host) ||
    /^192\.168\./.test(host) ||
    /^172\.(1[6-9]|2\d|3[01])\./.test(host) ||
    host === "::1"
  );
}

export function hostMatches(netloc: string, pattern: string): boolean {
  const { host, port } = splitHostPort(netloc);
  const p = splitHostPort(pattern);
  if (p.port === null) {
    if (port !== null && port !== 80 && port !== 443) return false;
  } else if (port !== p.port) return false;
  if (p.host.startsWith("*.")) return host.endsWith("." + p.host.slice(2));
  return host === p.host;
}

export type UrlCheck = { ok: true } | { ok: false; message: string };

export function checkStartUrl(raw: string, patterns: string[]): UrlCheck {
  const value = raw.trim();
  if (!value) return { ok: true };
  let url: URL;
  try {
    url = new URL(value);
  } catch {
    return { ok: false, message: "Enter a full URL, for example http://localhost:8080" };
  }
  if (url.protocol !== "http:" && url.protocol !== "https:") {
    return { ok: false, message: "Only http and https addresses can be opened." };
  }
  const netloc = url.port ? `${url.hostname}:${url.port}` : url.hostname;
  const host = url.hostname.replace(/^\[|\]$/g, "");
  const allowed = patterns.some(
    (p) => hostMatches(netloc, p) && !(p.startsWith("*.") && isPrivateLiteral(host)),
  );
  return allowed
    ? { ok: true }
    : { ok: false, message: `${netloc} is not on the allow-list. An admin can add it in Settings.` };
}
