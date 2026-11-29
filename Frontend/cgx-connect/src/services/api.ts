/**
 * Single import point for the UI: `import { api } from "@/services/api"`.
 * Chooses the live backend client or the built-in simulator based on VITE_DATA_MODE.
 */
import { isLive } from "@/config";
import { liveApi } from "./api.live";
import { mockApi, setApiOffline, NetworkError } from "./api.mock";

export const api = (isLive ? liveApi : mockApi) as typeof mockApi & typeof liveApi;
export { setApiOffline, NetworkError };
