/// <reference types="vite/client" />
interface ImportMetaEnv {
  readonly VITE_DATA_MODE?: "live" | "mock";
  readonly VITE_API_BASE_URL?: string;
  readonly VITE_POLL_MS?: string;
  readonly VITE_DEV_BEARER_TOKEN?: string;
  readonly VITE_ORG_NAME?: string;
}
interface ImportMeta { readonly env: ImportMetaEnv }
