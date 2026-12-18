/// <reference types="vitest/config" />
import { readFileSync } from 'node:fs';
import { defineConfig, loadEnv } from 'vite';
import react from '@vitejs/plugin-react';

// Backend base URL for the dev server proxy. The frontend never hardcodes the
// API origin in production builds: `VITE_API_BASE_URL` overrides it, and in
// development an empty value falls back to the same-origin `/api` proxy.
// The version shown in Settings comes from package.json at build time.
const pkg = JSON.parse(readFileSync(new URL('./package.json', import.meta.url), 'utf8')) as {
  version: string;
};

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '');
  const proxyTarget = env.VITE_PROXY_TARGET ?? 'http://127.0.0.1:8000';

  return {
    define: {
      __APP_VERSION__: JSON.stringify(pkg.version),
    },
    plugins: [react()],
    server: {
      // Bind explicitly to IPv4 loopback: on some Windows setups `localhost`
      // resolves to ::1 first, which breaks the Tauri devUrl and plain
      // 127.0.0.1 probes. The browser reaches the app via localhost either
      // way (IPv4 fallback).
      host: '127.0.0.1',
      // Tauri's devUrl expects the dev server on this exact port; failing
      // fast is safer than silently binding a different one.
      strictPort: true,
      proxy: {
        '/api': {
          target: proxyTarget,
          changeOrigin: true,
        },
        // Backend liveness probe for the sidebar/Settings indicator (Task
        // 07.6.1). `/health` lives outside the versioned `/api` prefix.
        '/health': {
          target: proxyTarget,
          changeOrigin: true,
        },
      },
      watch: {
        // Do not watch Rust build artifacts. `src-tauri/target` holds Cargo
        // outputs that are constantly written and file-locked on Windows
        // during Tauri compilation; watching them crashes Vite with
        // `EBUSY: resource busy or locked`. `src-tauri/gen` holds Tauri
        // generated assets and needs no hot reload either.
        ignored: ['**/src-tauri/target/**', '**/src-tauri/gen/**'],
      },
    },
    test: {
      environment: 'jsdom',
      setupFiles: './src/test/setup.ts',
      css: false,
    },
  };
});