# ResearchOS Frontend

React + TypeScript + Vite single-page application and the ResearchOS desktop
shell (Tauri 2). The workspace runs both as a browser app (development) and
as a native Windows desktop application.

## Stack

- React 19, TypeScript (strict), Vite 7
- React Router 7, TanStack Query 5
- Own minimal CSS design system (`src/styles/global.css`)
- Vitest + Testing Library (mocked fetch, no external API calls)
- Tauri 2 desktop shell (`src-tauri/`, Windows-first)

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

1. `VITE_API_BASE_URL` (see `.env.example`) — absolute backend origin.
2. Packaged Tauri build without an override — `http://127.0.0.1:8000` (the
   local backend; the Vite proxy does not exist in packaged builds).
3. Browser mode and Tauri **dev** (`tauri dev`, where the window loads the
   Vite dev server) — same-origin `/api/...`, served through the Vite dev
   proxy (`VITE_PROXY_TARGET`, default `http://127.0.0.1:8000`).

### CORS requirement for packaged desktop builds

In **desktop development** the window loads `http://127.0.0.1:5173` (the Vite
dev server binds to IPv4 loopback explicitly, matching `devUrl`) and API calls
go through the Vite proxy — no CORS is involved.

In **packaged desktop builds** the WebView origin is `http://tauri.localhost`
and requests hit the backend directly. The backend must then allow that
origin via CORS (for example, FastAPI `CORSMiddleware` with
`allow_origins=["http://tauri.localhost"]` and `allow_credentials=False`).
The current backend has no CORS middleware; enabling it is a separate backend
task. Until then, packaged builds work only when the backend is reachable
with permissive CORS, or when `VITE_API_BASE_URL` points at a CORS-enabled
deployment.

## Security configuration

- `src-tauri/capabilities/default.json` grants only `core:default` — no
  shell, filesystem, dialog, process or network plugins.
- No Tauri plugins are installed.
- A restrictive CSP is set in `src-tauri/tauri.conf.json`
  (`connect-src` allows only `self` and `http://127.0.0.1:8000`).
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
- No document reader / PDF viewer / translation views (planned follow-ups).