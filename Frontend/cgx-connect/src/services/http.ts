import { config } from "@/config";

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

/**
 * Demo role switcher support. In the backend's demo auth mode (FOREWIND_AUTH_MODE=demo) the role is taken from the
 * X-Demo-Role header. This is NOT authentication: in production (Databricks Apps) the backend ignores this header
 * and derives the role from the forwarded user identity.
 */
const roleFromHash = () => (window.location.hash.startsWith("#/exec") ? "executive" : window.location.hash.startsWith("#/tech") ? "technician" : "senior");
let demoRole: string = typeof window === "undefined" ? "senior" : roleFromHash();
export const setDemoRole = (r: string) => {
  demoRole = r;
};

/**
 * Thin fetch wrapper. Auth: on Databricks Apps the platform proxy forwards the user's identity
 * (x-forwarded-access-token / x-forwarded-email) to the backend, so the browser sends no secret.
 * For local dev set VITE_DEV_BEARER_TOKEN.
 */
function getAuthHeaders(): Record<string, string> {
  return { "X-Demo-Role": demoRole, ...(config.devToken ? { Authorization: `Bearer ${config.devToken}` } : {}) };
}

/** Engine API root: VITE_API_BASE_URL points at the frontend contract (/api/engine); the full REST API lives one level up (/api). */
export const apiRoot = config.apiBase.replace(/\/engine$/, "");

export async function http<T>(path: string, init: RequestInit & { json?: unknown; root?: boolean } = {}): Promise<T> {
  const { json, headers, root, ...rest } = init;
  let res: Response;
  try {
    res = await fetch(`${root ? apiRoot : config.apiBase}${path}`, {
      ...rest,
      headers: { Accept: "application/json", ...(json !== undefined ? { "Content-Type": "application/json" } : {}), ...getAuthHeaders(), ...headers },
      body: json !== undefined ? JSON.stringify(json) : rest.body,
    });
  } catch {
    throw new ApiError(0, "Unable to reach the backend. Check the connection or API base URL.");
  }
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try { msg = (await res.json()).error ?? msg; } catch { /* non-JSON error body */ }
    throw new ApiError(res.status, msg);
  }
  return res.status === 204 ? (undefined as T) : ((await res.json()) as T);
}
