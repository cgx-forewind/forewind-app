/**
 * Runtime configuration (build-time via Vite env, see .env.example).
 *  - VITE_DATA_MODE=live  → every screen reads from your backend (default). No seeded data.
 *  - VITE_DATA_MODE=mock  → built-in simulated engine + Demo mode (for presentations / UI work).
 */
export const config = {
  mode: (import.meta.env.VITE_DATA_MODE ?? "live") as "live" | "mock",
  apiBase: (import.meta.env.VITE_API_BASE_URL ?? "/api/engine").replace(/\/$/, ""),
  pollMs: Number(import.meta.env.VITE_POLL_MS ?? 5000),
  devToken: import.meta.env.VITE_DEV_BEARER_TOKEN ?? "",
  org: import.meta.env.VITE_ORG_NAME ?? "Your organisation",
};
export const isLive = config.mode === "live";
