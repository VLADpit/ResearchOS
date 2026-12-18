# ResearchOS Frontend

React + TypeScript + Vite single-page application and the ResearchOS desktop
shell (Tauri 2). The workspace runs both as a browser app (development) and
as a native Windows desktop application.

## Stack

- React 19, TypeScript (strict), Vite 7
- React Router 7, TanStack Query 5
- Own CSS design system: `src/styles/tokens.css` (primitive + semantic design
  tokens, light/dark themes via `[data-theme]`) and `src/styles/global.css`
  (component styles built exclusively on tokens); reusable base components in
  `src/components/` (Button, IconButton, Input, Badge, Card, Skeleton, Modal,
  Toast, ErrorBoundary, Breadcrumbs, StatusBadge)
- Vitest + Testing Library (mocked fetch, no external API calls)
- Tauri 2 desktop shell (`src-tauri/`, Windows-first)

## Application shell & routes

Desktop shell model (docs/ux_ui_audit.md §2): a persistent sidebar navigator
(collapse to an icon rail, keyboard navigation, backend health indicator
probing `GET /health`) plus the routed working area. The old top header menu
and footer were removed.

| Route | Page |
|---|---|
| `/` | Library (saved papers, filters, pagination) |
| `/search` | External paper search (auto-saved into the library) |
| `/papers/:paperId` | Paper detail, documents and processing pipeline |
| `/papers/:paperId/documents/:documentId/reader` | Structured reader with TOC, modes, translation, visual assets |
| `/settings` | Appearance (light/dark/system theme), app version, backend state |
| `*` | 404 |

- Theme preference (light/dark/system) is stored in localStorage and applied
  as `data-theme` on `<html>` before the first paint.
- Global toast system (`ToastProvider`) confirms only backend-confirmed
  actions; a route-level `ErrorBoundary` prevents render errors from taking
  down the window.
- In packaged Tauri builds the health probe follows the same origin
  resolution as the API client: both await the supervisor runtime config
  (`get_runtime_config`), which reports the ephemeral backend port from the
  fixed 8765-8774 range enumerated in the CSP `connect-src`. The CSP and the
  supervisor port list are kept in sync by `src/api/cspSync.test.ts`
  (resolves audit §1.7-30, Task 07.6.2).

## Prerequisites

### Browser mode

- Node.js 20+ (tested on Node 24)
- npm
- Running ResearchOS backend on `http://localhost:8000`

### Desktop mode (additional)

- [Rust (rustup)](https://rustup.rs/) — the Tauri shell is compiled with Cargo.
- Visual Studio Build Tools with the **MSVC** toolset and Windows SDK
  (download: <https://aka.ms/vs/17/release/vs_BuildTools.exe>).
- **WebView2 Runtime** — preinstalled on Windows 11; on other systems the
  packaged installer downloads the evergreen bootstrapper automatically.
- No CDN or network access is required at runtime: all frontend assets are
  bundled locally.

Install nothing extra for browser development — Tauri is never required to
run `npm run dev`.

## Commands (from this `frontend/` directory)

### Browser mode

```powershell
npm install
npm run dev        # http://localhost:5173, /api proxied to the backend
```

### Quality checks

```powershell
npm run test       # Vitest unit tests
npm run typecheck  # TypeScript strict
npm run lint       # ESLint
npm run build      # typecheck + production build (dist/)
```

### Desktop development mode

Requires the Rust prerequisites above. Starts the same Vite dev server and
opens the native window around it:

```powershell
npm run dev:desktop
```

### Desktop build (Windows)

```powershell
npm run build:desktop
```

Output: NSIS installer and portable `.exe` under `src-tauri/target/release/
bundle/`. The first build downloads the Rust crate dependencies and the
WiX/NSIS bundling tools.

## API connectivity

The API client (`src/api/client.ts`) resolves the backend origin in this
order:

1. Packaged Tauri build — the supervisor runtime config
   (`invoke('get_runtime_config')`): the ephemeral loopback origin from the
   fixed 8765-8774 range plus the per-run API token (`X-ROS-Token`). There is
   no hardcoded fallback origin: if the runtime config is unavailable the
   request fails explicitly instead of hitting an origin the CSP would block.
2. `VITE_API_BASE_URL` (see `.env.example`) — absolute backend origin override.
3. Browser mode and Tauri **dev** (`tauri dev`, where the window loads the
   Vite dev server) — same-origin `/api/...`, served through the Vite dev
   proxy (`VITE_PROXY_TARGET`, default `http://127.0.0.1:8000`).

### CORS requirement for packaged desktop builds

In **desktop development** the window loads `http://127.0.0.1:5173` (the Vite
dev server binds to IPv4 loopback explicitly, matching `devUrl`) and API calls
go through the Vite proxy — no CORS is involved.

In **packaged desktop builds** the WebView origin is `http://tauri.localhost`
and requests hit the backend directly. The backend supervisor already starts
the bundled backend with `CORS_ORIGIN=http://tauri.localhost`, and the backend
answers the CORS preflight before the per-run token gate; the token remains
the actual protection for non-browser local callers.

## Security configuration

- `src-tauri/capabilities/default.json` grants only `core:default` — no
  shell, filesystem, dialog, process or network plugins.
- No Tauri plugins are installed.
- A restrictive CSP is set in `src-tauri/tauri.conf.json`
  (`connect-src` allows only `self` and the fixed backend port range
  `http://127.0.0.1:8765`-`http://127.0.0.1:8774`, mirroring the supervisor
  `CANDIDATE_PORTS`; no wildcards). `src/api/cspSync.test.ts` fails the test
  suite when the CSP list, the supervisor ports and the API client drift
  apart (Task 07.6.2).
- No secrets are stored in frontend configuration; `.env` files are
  git-ignored.

## Icon generation

The app icon source is generated dependency-free and expanded by the Tauri
CLI:

```powershell
node scripts/generate-app-icon.mjs
npx tauri icon app-icon-src.png   # regenerates src-tauri/icons/
```

## Current limitations

- Windows-only target; mobile/Linux shells are not configured.
- The Python backend and PostgreSQL are not packaged; the desktop app
  expects a locally running backend.
- No auto-updates, code signing or installer distribution infrastructure.
- Audit stages 3–6 of `docs/ux_ui_audit.md` (library/search pagination and
  history fixes, Paper Detail layout, single-scroll Reader with reading
  settings and hotkeys, onboarding) remain planned follow-ups.