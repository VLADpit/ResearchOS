/**
 * Configuration synchronization checks for Task 07.6.2.
 *
 * The packaged WebView only allows backend connections listed in the CSP
 * `connect-src` of `tauri.conf.json`, while the supervisor picks the actual
 * backend port from `CANDIDATE_PORTS` in `src-tauri/src/supervisor.rs`. This
 * test fails when the two lists drift apart, when a wildcard would be
 * introduced, or when the API client reintroduces a hardcoded backend
 * origin that is not covered by the CSP.
 */
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';

// Vitest runs with the frontend directory as root, so the Tauri project
// files are resolved from the process CWD.
const tauriConfPath = resolve(process.cwd(), 'src-tauri/tauri.conf.json');
const supervisorPath = resolve(process.cwd(), 'src-tauri/src/supervisor.rs');
const clientPath = resolve(process.cwd(), 'src/api/client.ts');

const tauriConf = JSON.parse(readFileSync(tauriConfPath, 'utf8')) as {
  build: { devUrl: string };
  app: { security: { csp: string } };
};

const supervisorSource = readFileSync(supervisorPath, 'utf8');

const clientSource = readFileSync(clientPath, 'utf8');

/** The documented fixed loopback range for the packaged backend. */
const EXPECTED_PORTS = [8765, 8766, 8767, 8768, 8769, 8770, 8771, 8772, 8773, 8774];

function candidatePorts(): number[] {
  const match = supervisorSource.match(/CANDIDATE_PORTS:\s*\[u16;\s*\d+\]\s*=\s*\[([^\]]*)\]/);
  expect(match, 'CANDIDATE_PORTS declaration not found in supervisor.rs').not.toBeNull();
  const ports = (match as RegExpMatchArray)[1]
    .split(',')
    .map((entry) => entry.trim())
    .filter((entry) => /^\d+$/.test(entry))
    .map(Number);
  return ports;
}

function connectSrcSources(): string[] {
  const directive = tauriConf.app.security.csp
    .split(';')
    .map((part) => part.trim())
    .find((part) => part.startsWith('connect-src'));
  expect(directive, 'connect-src directive not found in CSP').toBeDefined();
  return (directive as string).slice('connect-src'.length).trim().split(/\s+/);
}

describe('Tauri CSP <-> supervisor port synchronization', () => {
  it('connect-src allows self plus exactly the supervisor candidate ports', () => {
    const sources = connectSrcSources();
    expect(sources[0]).toBe("'self'");
    const allowedPorts = sources
      .slice(1)
      .map((source) => {
        const match = source.match(/^http:\/\/127\.0\.0\.1:(\d+)$/);
        expect(match, `unexpected connect-src source: ${source}`).not.toBeNull();
        return Number((match as RegExpMatchArray)[1]);
      })
      .sort((a, b) => a - b);
    expect(allowedPorts).toEqual([...candidatePorts()].sort((a, b) => a - b));
  });

  it('supervisor candidate ports stay inside the documented 8765-8774 range', () => {
    const ports = candidatePorts();
    expect(ports).toHaveLength(EXPECTED_PORTS.length);
    expect(ports).toEqual(EXPECTED_PORTS);
  });

  it('never opens wildcard or non-loopback origins', () => {
    for (const source of connectSrcSources()) {
      expect(source).not.toContain('*');
      if (source !== "'self'") {
        expect(source).toMatch(/^http:\/\/127\.0\.0\.1:\d+$/);
      }
    }
  });

  it('API client has no hardcoded backend origin outside the CSP list', () => {
    // Any literal loopback origin in the client would desynchronise from the
    // CSP; the packaged origin must come from get_runtime_config only.
    expect(clientSource).not.toMatch(/127\.0\.0\.1:\d+/);
    expect(clientSource).not.toMatch(/localhost:\d+/);
  });

  it('keeps the Tauri dev URL intact so the Vite dev proxy keeps working', () => {
    expect(tauriConf.build.devUrl).toBe('http://127.0.0.1:5173');
  });
});