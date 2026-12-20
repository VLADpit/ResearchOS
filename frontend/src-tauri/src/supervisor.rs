//! Backend process supervisor (Task 07.5-E1).
//!
//! Owns the lifecycle of the frozen PyInstaller one-folder backend
//! (`researchos-backend.exe`) from application start to exit:
//!
//! - resolves the sidecar directory relative to the executable / app data
//!   (never relative to the process CWD),
//! - picks a free loopback port from a fixed candidate range (mirrored by
//!   the CSP in `tauri.conf.json`; no wildcard sources),
//! - generates a cryptographically secure per-run API token and injects an
//!   isolated environment (loopback host, port, token, database/storage
//!   config, worker flags) into the child process,
//! - probes `GET /health/ready` with a bounded timeout before the UI is
//!   considered ready,
//! - restarts a crashed backend once, then reports a stable failure,
//! - shuts the backend down gracefully via the ROS_SHUTDOWN_FILE signal
//!   (bounded wait, then kill), and
//! - kills orphaned backends left over from abnormal previous exits.
//!
//! Security notes: the API token is never written to any log file and never
//! included in `Debug` output; CORS is not treated as protection (the token
//! gate in the backend is). See docs/tauri_backend_supervisor.md.

use std::fs::{self, OpenOptions};
use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use rand::TryRngCore;

/// Fixed candidate loopback ports. Mirrored one-to-one in the CSP
/// `connect-src` list in `tauri.conf.json` (no wildcard sources allowed).
pub const CANDIDATE_PORTS: [u16; 10] = [
    8765, 8766, 8767, 8768, 8769, 8770, 8771, 8772, 8773, 8774,
];

const READINESS_TIMEOUT: Duration = Duration::from_secs(30);
const READINESS_POLL_INTERVAL: Duration = Duration::from_millis(500);
const MONITOR_POLL_INTERVAL: Duration = Duration::from_secs(2);
const SHUTDOWN_GRACE_TIMEOUT: Duration = Duration::from_secs(20);
const MAX_RESTARTS: u8 = 1;
/// Environment variables that must never leak into the frozen backend.
const POISONED_ENV_VARS: [&str; 3] = ["PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP"];
/// Environment variable prefixes that must never be inherited from the
/// parent process. The legacy ``TRANSLATION_PROVIDER_*`` variables were
/// removed from the supervisor contract (provider settings live exclusively
/// in the backend database now), but an old desktop session may still carry
/// them in its environment — inheriting them could resurrect a plaintext
/// provider configuration path that must stay dead.
const BLOCKED_ENV_PREFIXES: [&str; 1] = ["TRANSLATION_PROVIDER_"];

/// Builds the isolated child environment from the parent environment:
/// poisoned and blocked variables are dropped, then the per-run runtime
/// material is appended. Kept as a pure function so the leak guarantees are
/// unit-testable without spawning anything.
fn build_spawn_env(
    parent_vars: &[(String, String)],
    port: u16,
    token: &str,
    shutdown_file: &Path,
    database_url: &str,
    storage_root: &str,
    workers_enabled: bool,
) -> Vec<(String, String)> {
    let mut env: Vec<(String, String)> = parent_vars
        .iter()
        .filter(|(key, _)| {
            // Windows environment variable names are case-insensitive: a
            // stale session may carry the blocked/poisoned variables in any
            // casing, so the leak guarantee must not depend on the case the
            // parent process happened to use. The blocked names are stored
            // uppercase, hence the ASCII upper-casing of the key.
            let upper_key = key.to_ascii_uppercase();
            !POISONED_ENV_VARS.contains(&upper_key.as_str())
                && !BLOCKED_ENV_PREFIXES
                    .iter()
                    .any(|prefix| upper_key.starts_with(prefix))
        })
        .cloned()
        .collect();
    env.push(("ROS_HOST".into(), "127.0.0.1".into()));
    env.push(("ROS_PORT".into(), port.to_string()));
    env.push(("ROS_API_TOKEN".into(), token.to_string()));
    env.push((
        "ROS_SHUTDOWN_FILE".into(),
        shutdown_file.to_string_lossy().into_owned(),
    ));
    env.push(("DATABASE_URL".into(), database_url.to_string()));
    env.push(("STORAGE_ROOT".into(), storage_root.to_string()));
    // The packaged WebView origin must pass the backend CORS gate: the
    // token middleware alone would reject the CORS preflight (OPTIONS)
    // that the WebView sends before any /api/ request
    // (Task 07.5-E2.1 defect fix). CORS is outermost middleware and
    // answers preflights before auth; the token gate remains the actual
    // protection for non-browser callers.
    env.push(("CORS_ORIGIN".into(), "http://tauri.localhost".into()));
    if workers_enabled {
        env.push(("WORKER_ENABLED".into(), "true".into()));
        env.push(("TRANSLATION_WORKER_ENABLED".into(), "true".into()));
        env.push(("VISUAL_WORKER_ENABLED".into(), "true".into()));
    }
    // No TRANSLATION_PROVIDER_* forwarding: provider runtime material
    // (base URL, encrypted API key, model, timeout) comes exclusively
    // from the persisted provider settings in the backend database.
    env
}

/// Runtime configuration handed to the frontend via `get_runtime_config`.
#[derive(Clone)]
pub struct RuntimeConfig {
    pub base_url: String,
    pub token: String,
    pub backend_pid: Option<u32>,
}

impl std::fmt::Debug for RuntimeConfig {
    /// Redacts the token so accidental debug logging cannot leak it.
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("RuntimeConfig")
            .field("base_url", &self.base_url)
            .field("token", &"[REDACTED]")
            .field("backend_pid", &self.backend_pid)
            .finish()
    }
}

impl serde::Serialize for RuntimeConfig {
    fn serialize<S: serde::Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        use serde::ser::SerializeMap;
        let mut map = serializer.serialize_map(Some(3))?;
        map.serialize_entry("baseUrl", &self.base_url)?;
        map.serialize_entry("token", &self.token)?;
        map.serialize_entry("backendPid", &self.backend_pid)?;
        map.end()
    }
}

/// Public backend state snapshot for diagnostics (`get_backend_state`).
#[derive(Clone, serde::Serialize)]
#[serde(rename_all = "camelCase")]
pub struct BackendStateDto {
    pub state: String,
    pub error: Option<String>,
    pub backend_pid: Option<u32>,
    pub port: Option<u16>,
}

/// Optional per-machine supervisor configuration (JSON file). PostgreSQL is
/// not packaged at this stage, so the database location must come from here
/// or from the inherited environment (separate test configuration).
///
/// The legacy `translationProviderBaseUrl/ApiKey/Model` fields were removed:
/// translation provider settings now live exclusively in the backend database
/// (encrypted provider settings + active-provider selection), so the
/// supervisor never forwards a plaintext `TRANSLATION_PROVIDER_API_KEY` into
/// the backend environment. Unknown fields in an existing runtime-config.json
/// are ignored by serde, so old config files keep working.
#[derive(Clone, Default, serde::Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct SupervisorConfig {
    pub database_url: Option<String>,
    pub storage_root: Option<String>,
    /// Desktop enables the embedded workers by design; defaults to true.
    pub workers_enabled: Option<bool>,
}

/// Everything needed to (re)spawn the backend child process.
#[derive(Clone)]
struct SpawnPlan {
    exe: PathBuf,
    cwd: PathBuf,
    env: Vec<(String, String)>,
    port: u16,
    token: String,
    shutdown_file: PathBuf,
    backend_log: PathBuf,
    lock_file: PathBuf,
}

#[derive(Clone)]
enum SupervisorState {
    Starting,
    Ready,
    Failed(String),
}

struct Inner {
    child: Option<Child>,
    state: SupervisorState,
    runtime: Option<RuntimeConfig>,
    plan: Option<SpawnPlan>,
    restarts_left: u8,
    shutdown_requested: bool,
}
impl BackendSupervisor {
    /// Creates the supervisor without touching the filesystem: all heavy
    /// work happens in `start()` so failures surface as a diagnosable state
    /// instead of blocking window creation.
    pub fn new() -> Self {
        Self {
            inner: Mutex::new(Inner {
                child: None,
                state: SupervisorState::Starting,
                runtime: None,
                plan: None,
                restarts_left: MAX_RESTARTS,
                shutdown_requested: false,
            }),
            log_dir: log_dir(),
        }
    }

    /// Full startup sequence; runs on a background thread together with the
    /// shared hub used by the crash monitor.
    pub fn start(self: Arc<Self>) {
        match self.prepare() {
            Ok(plan) => {
                {
                    let mut inner = self.inner.lock().expect("supervisor lock poisoned");
                    inner.plan = Some(plan.clone());
                    inner.state = SupervisorState::Starting;
                }
                self.spawn_and_wait(&plan, self.clone());
            }
            Err(error) => {
                self.log(&format!("supervisor prepare failed: {error}"));
                self.set_failed(error);
            }
        }
    }

    /// Waits (bounded) for readiness and returns the runtime config.
    /// Used by the `get_runtime_config` Tauri command.
    pub fn wait_until_ready(&self, timeout: Duration) -> Result<RuntimeConfig, String> {
        let deadline = Instant::now() + timeout;
        loop {
            let (state, runtime) = {
                let inner = self.inner.lock().expect("supervisor lock poisoned");
                (inner.state.clone(), inner.runtime.clone())
            };
            match state {
                SupervisorState::Ready => {
                    return runtime.ok_or_else(|| "backend ready without runtime config".into());
                }
                SupervisorState::Failed(error) => return Err(error),
                SupervisorState::Starting => {
                    if Instant::now() >= deadline {
                        return Err(format!(
                            "Backend startup timed out after {}s. Diagnostics: {}",
                            timeout.as_secs(),
                            self.log_dir.join("supervisor.log").display()
                        ));
                    }
                    std::thread::sleep(Duration::from_millis(250));
                }
            }
        }
    }

    /// Current state snapshot for diagnostics.
    pub fn state(&self) -> BackendStateDto {
        let inner = self.inner.lock().expect("supervisor lock poisoned");
        let (state, error) = match &inner.state {
            SupervisorState::Starting => ("starting".to_string(), None),
            SupervisorState::Ready => ("ready".to_string(), None),
            SupervisorState::Failed(error) => ("failed".to_string(), Some(error.clone())),
        };
        BackendStateDto {
            state,
            error,
            backend_pid: inner.child.as_ref().map(Child::id),
            port: inner.plan.as_ref().map(|plan| plan.port),
        }
    }

    /// Graceful shutdown: signal file -> bounded wait -> kill -> cleanup.
    pub fn shutdown(&self) {
        let plan = {
            let mut inner = self.inner.lock().expect("supervisor lock poisoned");
            inner.shutdown_requested = true;
            inner.plan.clone()
        };
        let Some(plan) = plan else { return };

        // Trigger the backend's ROS_SHUTDOWN_FILE watcher: it runs the normal
        // uvicorn lifespan shutdown (workers drain, engine disposed).
        let _ = fs::write(&plan.shutdown_file, b"");
        let deadline = Instant::now() + SHUTDOWN_GRACE_TIMEOUT;
        loop {
            let exited = {
                let mut inner = self.inner.lock().expect("supervisor lock poisoned");
                match inner.child.as_mut() {
                    None => true,
                    Some(child) => child.try_wait().map(|status| status.is_some()).unwrap_or(true),
                }
            };
            if exited {
                self.log("backend exited gracefully");
                break;
            }
            if Instant::now() >= deadline {
                // Last resort: kill. Workers recover via lease expiry on the
                // next start (documented in docs/tauri_backend_supervisor.md).
                let mut inner = self.inner.lock().expect("supervisor lock poisoned");
                if let Some(child) = inner.child.as_mut() {
                    let _ = child.kill();
                    let _ = child.wait();
                }
                self.log("backend did not exit within grace period; killed");
                break;
            }
            std::thread::sleep(Duration::from_millis(250));
        }
        let _ = fs::remove_file(&plan.shutdown_file);
        let _ = fs::remove_file(&plan.lock_file);
    }
}

/// Managed state holder exposed to Tauri commands.
#[derive(Clone)]
pub struct SupervisorHub(pub Arc<BackendSupervisor>);

pub struct BackendSupervisor {
    inner: Mutex<Inner>,
    /// Log directory for supervisor.log (resolved once at construction).
    log_dir: PathBuf,
}
impl BackendSupervisor {
    fn set_failed(&self, error: impl Into<String>) {
        let mut inner = self.inner.lock().expect("supervisor lock poisoned");
        inner.state = SupervisorState::Failed(error.into());
    }

    fn log(&self, message: &str) {
        append_log_line(&self.log_dir.join("supervisor.log"), message);
    }

    /// Resolves config, directories, port, token and the spawn environment.
    fn prepare(&self) -> Result<SpawnPlan, String> {
        let data_dir = app_data_dir();
        fs::create_dir_all(&data_dir)
            .map_err(|e| format!("cannot create {}: {e}", data_dir.display()))?;
        fs::create_dir_all(&self.log_dir).ok();
        fs::create_dir_all(data_dir.join("documents")).ok();

        // Orphan guard: kill a backend left behind by an abnormal previous
        // exit before starting a new one.
        let lock_file = data_dir.join("backend.lock.json");
        kill_orphan_backend(&lock_file, &self.log_dir);

        let config = load_supervisor_config(&data_dir)?;
        let database_url = config
            .database_url
            .clone()
            .or_else(|| std::env::var("DATABASE_URL").ok())
            .ok_or_else(|| {
                "DATABASE_URL is not configured: create runtime-config.json (databaseUrl) \
                 under the ResearchOS app-data directory or set the DATABASE_URL \
                 environment variable"
                    .to_string()
            })?;
        let storage_root = config
            .storage_root
            .clone()
            .unwrap_or_else(|| data_dir.join("documents").to_string_lossy().into_owned());
        let workers_enabled = config.workers_enabled.unwrap_or(true);

        let port = select_port()?;
        let token = generate_token();
        let exe = resolve_sidecar_exe()?;
        let shutdown_file = data_dir.join("backend.shutdown");
        // A stale signal file from a previous run would kill the new backend.
        let _ = fs::remove_file(&shutdown_file);

        let env = build_spawn_env(
            &std::env::vars().collect::<Vec<(String, String)>>(),
            port,
            &token,
            &shutdown_file,
            &database_url,
            &storage_root,
            workers_enabled,
        );

        let plan = SpawnPlan {
            cwd: exe.parent().unwrap_or_else(|| Path::new(".")).to_path_buf(),
            exe,
            env,
            port,
            token,
            shutdown_file,
            backend_log: self.log_dir.join("backend.jsonl"),
            lock_file,
        };
        // Deliberately no token or other secret in this log line.
        self.log(&format!(
            "supervisor prepared: port {}, sidecar {}, workers {workers_enabled}",
            plan.port,
            plan.exe.display()
        ));
        Ok(plan)
    }
}
impl BackendSupervisor {
    /// Spawns the backend and polls readiness with a bounded timeout. On
    /// success the crash monitor thread takes over.
    fn spawn_and_wait(&self, plan: &SpawnPlan, hub: Arc<BackendSupervisor>) {
        let runtime = match spawn_backend(plan) {
            Ok(child) => {
                let pid = child.id();
                {
                    let mut inner = self.inner.lock().expect("supervisor lock poisoned");
                    inner.child = Some(child);
                }
                write_lock_file(&plan.lock_file, pid, plan.port);
                RuntimeConfig {
                    base_url: format!("http://127.0.0.1:{}", plan.port),
                    token: plan.token.clone(),
                    backend_pid: Some(pid),
                }
            }
            Err(error) => {
                self.log(&format!("backend spawn failed: {error}"));
                self.handle_spawn_failure(&error);
                return;
            }
        };

        let deadline = Instant::now() + READINESS_TIMEOUT;
        loop {
            let exited = {
                let mut inner = self.inner.lock().expect("supervisor lock poisoned");
                match inner.child.as_mut() {
                    None => None,
                    Some(child) => child.try_wait().ok().flatten(),
                }
            };
            if let Some(status) = exited {
                let error = format!(
                    "backend exited during startup ({status}); see {}",
                    plan.backend_log.display()
                );
                self.log(&error);
                self.handle_spawn_failure(&error);
                return;
            }
            if probe_ready(plan.port) {
                self.log("backend ready");
                {
                    let mut inner = self.inner.lock().expect("supervisor lock poisoned");
                    inner.state = SupervisorState::Ready;
                    inner.runtime = Some(runtime);
                }
                // Crash monitor: one automatic restart, then stable failure.
                std::thread::spawn(move || monitor_loop(hub));
                return;
            }
            if Instant::now() >= deadline {
                let error = format!(
                    "backend did not become ready within {}s; see {}",
                    READINESS_TIMEOUT.as_secs(),
                    plan.backend_log.display()
                );
                self.log(&error);
                self.handle_spawn_failure(&error);
                return;
            }
            std::thread::sleep(READINESS_POLL_INTERVAL);
        }
    }

    /// One bounded automatic restart on crash, then a stable failure state.
    fn handle_spawn_failure(&self, error: &str) {
        let retry = {
            let mut inner = self.inner.lock().expect("supervisor lock poisoned");
            if inner.restarts_left == 0 {
                false
            } else {
                inner.restarts_left -= 1;
                true
            }
        };
        if !retry {
            self.set_failed(error);
            return;
        }
        self.log(&format!("restarting backend after failure: {error}"));
        let plan = {
            let inner = self.inner.lock().expect("supervisor lock poisoned");
            inner.plan.clone()
        };
        match plan {
            Some(plan) => self.spawn_restart(&plan),
            None => self.set_failed(error),
        }
    }

    /// Restart attempt without spawning a second monitor thread: the
    /// original monitor keeps watching the process after a successful
    /// restart.
    fn spawn_restart(&self, plan: &SpawnPlan) {
        let runtime = match spawn_backend(plan) {
            Ok(child) => {
                let pid = child.id();
                {
                    let mut inner = self.inner.lock().expect("supervisor lock poisoned");
                    inner.child = Some(child);
                }
                write_lock_file(&plan.lock_file, pid, plan.port);
                RuntimeConfig {
                    base_url: format!("http://127.0.0.1:{}", plan.port),
                    token: plan.token.clone(),
                    backend_pid: Some(pid),
                }
            }
            Err(error) => {
                self.log(&format!("backend restart spawn failed: {error}"));
                self.set_failed(format!("backend restart failed: {error}"));
                return;
            }
        };
        let deadline = Instant::now() + READINESS_TIMEOUT;
        loop {
            let exited = {
                let mut inner = self.inner.lock().expect("supervisor lock poisoned");
                match inner.child.as_mut() {
                    None => None,
                    Some(child) => child.try_wait().ok().flatten(),
                }
            };
            if let Some(status) = exited {
                self.log(&format!("backend exited during restart startup ({status})"));
                self.set_failed(format!(
                    "backend restart failed: exited during startup ({status})"
                ));
                return;
            }
            if probe_ready(plan.port) {
                self.log("backend restarted and ready");
                let mut inner = self.inner.lock().expect("supervisor lock poisoned");
                inner.state = SupervisorState::Ready;
                inner.runtime = Some(runtime);
                return;
            }
            if Instant::now() >= deadline {
                self.log("backend restart readiness timeout");
                self.set_failed("backend restart timed out waiting for readiness");
                return;
            }
            std::thread::sleep(READINESS_POLL_INTERVAL);
        }
    }
}
/// Watches the backend process and performs one bounded automatic restart
/// after an unexpected exit. Exits when a shutdown was requested.
fn monitor_loop(hub: Arc<BackendSupervisor>) {
    loop {
        std::thread::sleep(MONITOR_POLL_INTERVAL);
        let child_exited = {
            let mut inner = hub.inner.lock().expect("supervisor lock poisoned");
            if inner.shutdown_requested {
                return;
            }
            match inner.child.as_mut() {
                None => false,
                Some(child) => child.try_wait().ok().flatten().is_some(),
            }
        };
        if !child_exited {
            continue;
        }
        let has_plan = {
            let inner = hub.inner.lock().expect("supervisor lock poisoned");
            inner.plan.is_some()
        };
        if !has_plan {
            hub.log("backend exited but no spawn plan is available");
            hub.set_failed("backend exited unexpectedly");
            return;
        }
        hub.log("backend process exited unexpectedly");
        hub.handle_spawn_failure("backend crashed");
        if hub.state().state == "failed" {
            return;
        }
    }
}

/// Spawns the frozen backend child process with the isolated environment.
fn spawn_backend(plan: &SpawnPlan) -> Result<Child, String> {
    let log_file = OpenOptions::new()
        .create(true)
        .append(true)
        .open(&plan.backend_log)
        .map_err(|e| format!("cannot open backend log: {e}"))?;
    let err_log = log_file
        .try_clone()
        .map_err(|e| format!("cannot clone backend log handle: {e}"))?;

    let mut command = Command::new(&plan.exe);
    command
        .current_dir(&plan.cwd)
        .env_clear()
        .stdin(Stdio::null())
        .stdout(Stdio::from(log_file))
        .stderr(Stdio::from(err_log));
    for (key, value) in &plan.env {
        command.env(key, value);
    }
    #[cfg(windows)]
    // CREATE_NO_WINDOW: the frozen backend is a console-less GUI-subsystem
    // app anyway; the flag guarantees no console window ever flashes.
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        command.creation_flags(CREATE_NO_WINDOW);
    }
    let child = command
        .spawn()
        .map_err(|e| format!("cannot spawn {}: {e}", plan.exe.display()))?;
    // Note: std::process::Child has no kill-on-drop semantics; leftover
    // processes from abnormal exits are handled by the orphan guard on the
    // next supervisor start (kill_orphan_backend).
    Ok(child)
}

/// Minimal HTTP GET readiness probe over a raw loopback TCP connection.
/// Returns true only for a `200` response on `/health/ready`. No external
/// HTTP client is needed for a plain-HTTP loopback check, and the probe
/// deliberately never carries the API token (health endpoints are open by
/// design and expose no data).
fn probe_ready(port: u16) -> bool {
    let mut stream = match TcpStream::connect(("127.0.0.1", port)) {
        Ok(stream) => stream,
        Err(_) => return false,
    };
    if stream.set_read_timeout(Some(Duration::from_secs(2))).is_err() {
        return false;
    }
    let request = format!(
        "GET /health/ready HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUser-Agent: ResearchOS-Supervisor\r\nConnection: close\r\n\r\n"
    );
    if stream.write_all(request.as_bytes()).is_err() {
        return false;
    }
    let mut response = String::new();
    if stream.read_to_string(&mut response).is_err() {
        return false;
    }
    response
        .lines()
        .next()
        .is_some_and(|status_line| status_line.starts_with("HTTP/") && status_line.contains(" 200"))
}

/// Picks the first free port from the fixed candidate range. The range is
/// mirrored by the CSP in `tauri.conf.json`.
fn select_port() -> Result<u16, String> {
    for &port in &CANDIDATE_PORTS {
        if TcpListener::bind(("127.0.0.1", port)).is_ok() {
            return Ok(port);
        }
    }
    Err(format!(
        "no free loopback port in the configured range ({}-{}); close the \
         conflicting application or adjust CANDIDATE_PORTS",
        CANDIDATE_PORTS.first().unwrap_or(&0),
        CANDIDATE_PORTS.last().unwrap_or(&0),
    ))
}

/// Cryptographically secure per-run API token (64 hex characters) sourced
/// from the operating system CSPRNG. Also reused for the embedded PostgreSQL
/// password (Task 07.5-E2.3): a hex string is URL-safe in connection strings.
pub(crate) fn generate_token() -> String {
    let mut bytes = [0u8; 32];
    rand::rngs::OsRng
        .try_fill_bytes(&mut bytes)
        .expect("OS random number generator failed");
    bytes.iter().map(|byte| format!("{byte:02x}")).collect()
}
/// Application data directory (the research "vault"). Windows-first via
/// APPDATA; falls back to a temporary directory on other platforms so the
/// code stays compilable/portable, though the product targets Windows.
pub fn app_data_dir() -> PathBuf {
    std::env::var("APPDATA")
        .map(PathBuf::from)
        .map(|base| base.join("ResearchOS"))
        .unwrap_or_else(|_| std::env::temp_dir().join("ResearchOS"))
}

/// Log directory (%LOCALAPPDATA%\ResearchOS\logs on Windows).
pub fn log_dir() -> PathBuf {
    std::env::var("LOCALAPPDATA")
        .map(PathBuf::from)
        .map(|base| base.join("ResearchOS").join("logs"))
        .unwrap_or_else(|_| app_data_dir().join("logs"))
}

/// Appends one timestamped line to a supervisor log file. Best-effort: a
/// broken log file must never crash the supervisor. Callers must never pass
/// secrets (tokens, keys, connection strings) into this function.
pub(crate) fn append_log_line(log_file: &Path, message: &str) {
    if let Ok(mut file) = OpenOptions::new().create(true).append(true).open(log_file) {
        let timestamp = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|delta| delta.as_secs())
            .unwrap_or_default();
        let _ = writeln!(file, "{timestamp} {message}");
    }
}

/// Loads the optional supervisor config file (separate test configuration).
/// Precedence: ROS_SUPERVISOR_CONFIG env var, then
/// <app-data>\runtime-config.json. Missing file is fine: the inherited
/// environment supplies DATABASE_URL.
pub(crate) fn load_supervisor_config(data_dir: &Path) -> Result<SupervisorConfig, String> {
    let config_path = std::env::var("ROS_SUPERVISOR_CONFIG")
        .map(PathBuf::from)
        .unwrap_or_else(|_| data_dir.join("runtime-config.json"));
    if !config_path.exists() {
        return Ok(SupervisorConfig::default());
    }
    let content = fs::read_to_string(&config_path)
        .map_err(|e| format!("cannot read {}: {e}", config_path.display()))?;
    serde_json::from_str(&content)
        .map_err(|e| format!("invalid JSON in {}: {e}", config_path.display()))
}

/// Resolves the sidecar executable without relying on the process CWD:
/// 1. ROS_BACKEND_DIR environment override (tests/dev),
/// 2. <resource dir>/researchos-backend/researchos-backend.exe (bundled;
///    TAURI_RESOURCE_DIR is exported by the shell setup hook),
/// 3. <current exe dir>/researchos-backend/researchos-backend.exe.
pub(crate) fn resolve_sidecar_exe() -> Result<PathBuf, String> {
    let mut attempted: Vec<PathBuf> = Vec::new();

    if let Ok(dir) = std::env::var("ROS_BACKEND_DIR") {
        let candidate = PathBuf::from(&dir).join("researchos-backend.exe");
        if candidate.is_file() {
            return Ok(candidate);
        }
        attempted.push(candidate);
    }
    if let Ok(resource_dir) = std::env::var("TAURI_RESOURCE_DIR") {
        let candidate =
            PathBuf::from(resource_dir).join("researchos-backend/researchos-backend.exe");
        if candidate.is_file() {
            return Ok(candidate);
        }
        attempted.push(candidate);
    }
    if let Ok(current_exe) = std::env::current_exe() {
        if let Some(exe_dir) = current_exe.parent() {
            let candidate = exe_dir.join("researchos-backend/researchos-backend.exe");
            if candidate.is_file() {
                return Ok(candidate);
            }
            attempted.push(candidate);
        }
    }
    Err(format!(
        "backend sidecar not found. Looked at: {}. Build it with \
         scripts\\build_backend_sidecar.ps1 or set ROS_BACKEND_DIR.",
        attempted
            .iter()
            .map(|path| path.display().to_string())
            .collect::<Vec<_>>()
            .join(", ")
    ))
}

/// Writes the orphan-guard lock file with the current backend PID/port.
fn write_lock_file(lock_file: &Path, pid: u32, port: u16) {
    let payload = serde_json::json!({
        "backend_pid": pid,
        "port": port,
        "started_at": SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|delta| delta.as_secs())
            .unwrap_or_default(),
    });
    let _ = fs::write(lock_file, payload.to_string());
}

/// Orphan guard: if a previous abnormal exit left a backend process alive,
/// terminate it before the new supervisor starts. Worker leases make the
/// forced termination survivable (claims expire and are recovered).
fn kill_orphan_backend(lock_file: &Path, log_dir: &Path) {
    let Ok(content) = fs::read_to_string(lock_file) else {
        return;
    };
    let Ok(parsed) = serde_json::from_str::<serde_json::Value>(&content) else {
        return;
    };
    let Some(pid) = parsed.get("backend_pid").and_then(|value| value.as_u64()) else {
        return;
    };
    if pid == u64::from(std::process::id()) {
        return;
    }
    // taskkill fails when the process is already gone; any outcome is
    // acceptable here, only the log line matters.
    let outcome = Command::new("taskkill")
        .args(["/PID", &pid.to_string(), "/F"])
        .status();
    append_log_line(
        &log_dir.join("supervisor.log"),
        &format!("orphan guard: backend pid {pid} cleanup: {outcome:?}"),
    );
    let _ = fs::remove_file(lock_file);
}

/// Tauri command: runtime configuration for the frontend (blocks, bounded,
/// until the backend is ready or a stable failure is reported).
#[tauri::command]
pub fn get_runtime_config(hub: tauri::State<'_, SupervisorHub>) -> Result<RuntimeConfig, String> {
    hub.0.wait_until_ready(Duration::from_secs(45))
}

/// Tauri command: current backend state for boot/diagnostics UI.
#[tauri::command]
pub fn get_backend_state(hub: tauri::State<'_, SupervisorHub>) -> BackendStateDto {
    hub.0.state()
}
#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn token_is_64_hex_characters_and_random() {
        let first = generate_token();
        let second = generate_token();
        assert_eq!(first.len(), 64);
        assert!(first.chars().all(|c| c.is_ascii_hexdigit()));
        assert_ne!(first, second);
    }

    #[test]
    fn runtime_config_debug_redacts_token() {
        let config = RuntimeConfig {
            base_url: "http://127.0.0.1:8765".into(),
            token: "super-secret".into(),
            backend_pid: Some(42),
        };
        let debug = format!("{config:?}");
        assert!(!debug.contains("super-secret"));
        assert!(debug.contains("[REDACTED]"));
    }

    #[test]
    fn select_port_returns_candidate_or_error() {
        // The OS almost always has a free port in the range; the important
        // guarantee is that the result is one of the CSP-mirrored ports.
        if let Ok(port) = select_port() {
            assert!(CANDIDATE_PORTS.contains(&port));
        }
    }

    #[test]
    fn probe_ready_fails_on_closed_port() {
        // Bind then release a port; nothing listens on it afterwards.
        let port = {
            let listener = TcpListener::bind(("127.0.0.1", 0)).expect("bind");
            listener.local_addr().expect("addr").port()
        };
        assert!(!probe_ready(port));
    }

    #[test]
    fn supervisor_config_reads_core_fields_only() {
        let json = r#"{
            "databaseUrl": "postgresql+asyncpg://user:pw@127.0.0.1:5432/researchos",
            "storageRoot": "C:\\vault\\documents",
            "workersEnabled": false
        }"#;
        let config: SupervisorConfig = serde_json::from_str(json).expect("valid config");
        assert_eq!(
            config.database_url.as_deref(),
            Some("postgresql+asyncpg://user:pw@127.0.0.1:5432/researchos")
        );
        assert_eq!(config.storage_root.as_deref(), Some("C:\\vault\\documents"));
        assert_eq!(config.workers_enabled, Some(false));
    }

    #[test]
    fn supervisor_config_ignores_legacy_translation_provider_fields() {
        // Old runtime-config.json files may still carry the removed legacy
        // provider fields (including the plaintext API key). They must be
        // ignored silently: the key never reaches the backend environment,
        // while the core fields keep working.
        let json = r#"{
            "databaseUrl": "postgresql+asyncpg://user:pw@127.0.0.1:5432/researchos",
            "workersEnabled": true,
            "translationProviderBaseUrl": "https://legacy.example.test/v1",
            "translationProviderApiKey": "sk-***",
            "translationProviderModel": "legacy-model"
        }"#;
        let config: SupervisorConfig = serde_json::from_str(json).expect("legacy config parses");
        assert_eq!(
            config.database_url.as_deref(),
            Some("postgresql+asyncpg://user:pw@127.0.0.1:5432/researchos")
        );
        assert_eq!(config.workers_enabled, Some(true));
    }

    #[test]
    fn supervisor_config_defaults_are_empty() {
        let config = SupervisorConfig::default();
        assert!(config.database_url.is_none());
        assert!(config.storage_root.is_none());
        assert!(config.workers_enabled.is_none());
    }

    #[test]
    fn spawn_env_never_inherits_legacy_translation_provider_variables() {
        // A stale desktop session may still carry the removed plaintext
        // provider variables (and poisoned Python variables) in its
        // environment. None of them may reach the frozen backend.
        let parent = vec![
            ("PATH".to_string(), "C:\\Windows".to_string()),
            ("SYSTEMROOT".to_string(), "C:\\Windows".to_string()),
            ("TRANSLATION_PROVIDER_BASE_URL".to_string(), "https://legacy.example.test/v1".to_string()),
            ("TRANSLATION_PROVIDER_API_KEY".to_string(), "sk-***".to_string()),
            ("TRANSLATION_PROVIDER_MODEL".to_string(), "legacy-model".to_string()),
            ("TRANSLATION_PROVIDER_TIMEOUT_SECONDS".to_string(), "60".to_string()),
            ("PYTHONPATH".to_string(), "C:\\poison".to_string()),
            ("PYTHONHOME".to_string(), "C:\\poison".to_string()),
            ("PYTHONSTARTUP".to_string(), "C:\\poison.py".to_string()),
        ];
        let env = build_spawn_env(
            &parent,
            8765,
            "test-token",
            Path::new("C:\\vault\\backend.shutdown"),
            "postgresql+asyncpg://user:pw@127.0.0.1:5432/researchos",
            "C:\\vault\\documents",
            true,
        );
        let keys: Vec<&str> = env.iter().map(|(key, _)| key.as_str()).collect();
        assert!(!keys.contains(&"TRANSLATION_PROVIDER_BASE_URL"));
        assert!(!keys.contains(&"TRANSLATION_PROVIDER_API_KEY"));
        assert!(!keys.contains(&"TRANSLATION_PROVIDER_MODEL"));
        assert!(!keys.contains(&"TRANSLATION_PROVIDER_TIMEOUT_SECONDS"));
        assert!(!keys.contains(&"PYTHONPATH"));
        assert!(!keys.contains(&"PYTHONHOME"));
        assert!(!keys.contains(&"PYTHONSTARTUP"));
        // No value of a blocked variable may survive under any key.
        assert!(!env.iter().any(|(_, value)| value == "sk-***"));
    }

    #[test]
    fn spawn_env_keeps_required_runtime_variables() {
        // The filtered inheritance must not drop anything the backend needs:
        // ordinary OS variables and all per-run runtime material survive.
        let parent = vec![
            ("PATH".to_string(), "C:\\Windows".to_string()),
            ("SYSTEMROOT".to_string(), "C:\\Windows".to_string()),
            ("USERPROFILE".to_string(), "C:\\Users\\dev".to_string()),
        ];
        let env = build_spawn_env(
            &parent,
            8766,
            "test-token",
            Path::new("C:\\vault\\backend.shutdown"),
            "postgresql+asyncpg://user:pw@127.0.0.1:5432/researchos",
            "C:\\vault\\documents",
            true,
        );
        let lookup = |key: &str| env.iter().find(|(k, _)| k == key).map(|(_, v)| v.as_str());
        assert_eq!(lookup("PATH"), Some("C:\\Windows"));
        assert_eq!(lookup("SYSTEMROOT"), Some("C:\\Windows"));
        assert_eq!(lookup("USERPROFILE"), Some("C:\\Users\\dev"));
        assert_eq!(lookup("ROS_HOST"), Some("127.0.0.1"));
        assert_eq!(lookup("ROS_PORT"), Some("8766"));
        assert_eq!(lookup("ROS_API_TOKEN"), Some("test-token"));
        assert_eq!(lookup("DATABASE_URL"), Some("postgresql+asyncpg://user:pw@127.0.0.1:5432/researchos"));
        assert_eq!(lookup("STORAGE_ROOT"), Some("C:\\vault\\documents"));
        assert_eq!(lookup("CORS_ORIGIN"), Some("http://tauri.localhost"));
        assert_eq!(lookup("WORKER_ENABLED"), Some("true"));
        assert_eq!(lookup("TRANSLATION_WORKER_ENABLED"), Some("true"));
        assert_eq!(lookup("VISUAL_WORKER_ENABLED"), Some("true"));
    }

    #[test]
    fn spawn_env_omits_worker_flags_when_workers_disabled() {
        let parent = vec![("PATH".to_string(), "C:\\Windows".to_string())];
        let env = build_spawn_env(
            &parent,
            8767,
            "test-token",
            Path::new("C:\\vault\\backend.shutdown"),
            "postgresql+asyncpg://user:pw@127.0.0.1:5432/researchos",
            "C:\\vault\\documents",
            false,
        );
        let keys: Vec<&str> = env.iter().map(|(key, _)| key.as_str()).collect();
        assert!(!keys.contains(&"WORKER_ENABLED"));
        assert!(!keys.contains(&"TRANSLATION_WORKER_ENABLED"));
        assert!(!keys.contains(&"VISUAL_WORKER_ENABLED"));
        // The worker toggle itself is not a provider variable: the enabled
        // worker flag name must never be confused with the blocked prefix.
        assert!(keys.contains(&"ROS_HOST"));
    }

    #[test]
    fn spawn_env_filters_poisoned_and_provider_vars_case_insensitively() {
        // Windows environment variable names are case-insensitive: a stale
        // desktop session may carry the blocked provider variables and the
        // poisoned Python variables in lowercase or mixed case. None of them
        // may reach the frozen backend under any casing.
        let parent = vec![
            ("PATH".to_string(), "C:\\Windows".to_string()),
            (
                "translation_provider_api_key".to_string(),
                "sk-***".to_string(),
            ),
            (
                "Translation_Provider_Base_Url".to_string(),
                "https://legacy.example.test/v1".to_string(),
            ),
            (
                "TRANSLATION_PROVIDER_MODEL".to_string(),
                "legacy-model".to_string(),
            ),
            ("pythonpath".to_string(), "C:\\poison".to_string()),
            ("PyThOnHoMe".to_string(), "C:\\poison".to_string()),
            ("PYTHONSTARTUP".to_string(), "C:\\poison.py".to_string()),
        ];
        let env = build_spawn_env(
            &parent,
            8768,
            "test-token",
            Path::new("C:\\vault\\backend.shutdown"),
            "postgresql+asyncpg://user:pw@127.0.0.1:5432/researchos",
            "C:\\vault\\documents",
            true,
        );
        // No blocked/poisoned key survives under any casing.
        for (key, _) in &env {
            let upper_key = key.to_ascii_uppercase();
            assert!(!upper_key.starts_with("TRANSLATION_PROVIDER_"));
            assert!(!["PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP"].contains(&upper_key.as_str()));
        }
        // No value of a blocked variable may survive under any key either.
        assert!(!env.iter().any(|(_, value)| value == "sk-***"));
        // The worker flag must survive: it is not under the blocked prefix,
        // even though it shares the "TRANSLATION_" start.
        let keys: Vec<&str> = env.iter().map(|(key, _)| key.as_str()).collect();
        assert!(keys.contains(&"TRANSLATION_WORKER_ENABLED"));
    }
}
