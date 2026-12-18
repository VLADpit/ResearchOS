/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** Absolute backend origin; empty means same-origin (Vite dev proxy). */
  readonly VITE_API_BASE_URL?: string;
  /** Dev-server proxy target for /api (development only). */
  readonly VITE_PROXY_TARGET?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}

/** Build-time frontend version injected by vite.config.ts from package.json. */
declare const __APP_VERSION__: string;