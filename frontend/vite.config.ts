/// <reference types="vitest/config" />
import { defineConfig, loadEnv } from 'vite';
import react from '@vitejs/plugin-react';

// Backend base URL for the dev server proxy. The frontend never hardcodes the
// API origin in production builds: `VITE_API_BASE_URL` overrides it, and in
// development an empty value falls back to the same-origin `/api` proxy.
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '');
  const proxyTarget = env.VITE_PROXY_TARGET ?? 'http://localhost:8000';

  return {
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
      },
    },
    test: {
      environment: 'jsdom',
      setupFiles: './src/test/setup.ts',
      css: false,
    },
  };
});