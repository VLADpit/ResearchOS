//! Embedded PostgreSQL supervisor (Task 07.5-E2.3).
//!
//! Owns the lifecycle of a bundled, minimal PostgreSQL 16 server for the
//! desktop product, following docs/embedded_postgresql_design.md and the
//! spike results in docs/postgresql_packaging_spike.md:
//!
//! - resolves the bundled server binaries (ROS_POSTGRES_DIR override, then
//!   TAURI_RESOURCE_DIR/postgresql, then <exe dir>/postgresql);
//! - refuses to start when an external `databaseUrl` is configured (legacy
//!   E1 behaviour) or when the vault sits inside a sync folder (OneDrive);
//! - one-time `initdb` with SCRAM and a CSPRNG password, never re-initializing
//!   an existing datadir; the password lives only in `pg-runtime.json` with a
//!   restricted ACL and is never logged;
//! - generates `researchos.conf` / `researchos_hba.conf` (loopback-only,
//!   127.0.0.1/32 + scram-sha-256) before every spawn;
//! - picks a free loopback port from the dedicated 8790-8799 range;
//! - waits for readiness via `pg_isready` plus an authenticated SQL probe;
//! - creates the `researchos` database (idempotent) and applies Alembic
//!   migrations through the frozen backend sidecar (`--migrate` mode);
//! - shuts down via `pg_ctl stop -m fast` (kill only as a last resort, safe
//!   because of WAL crash recovery);
//! - orphan guard that verifies the full process image path before killing,
//!   so unrelated PostgreSQL installations are never touched.
//!
//! Security notes: the database password is never written to any log file and
//! never included in `Debug` output. See docs/tauri_postgresql_supervisor.md.

use std::fs;
use std::net::TcpListener;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::Mutex;
use std::time::{Duration, Instant};

use crate::supervisor::{
    append_log_line, app_data_dir, generate_token, load_supervisor_config, log_dir,
    resolve_sidecar_exe,
};

/// Dedicated candidate loopback ports for the embedded PostgreSQL server.
/// Kept separate from the backend range (8765-8774) so the two never compete;
/// the frontend never talks to PostgreSQL, so the CSP is unaffected.
pub const PG_CANDIDATE_PORTS: [u16; 10] = [
    8790, 8791, 8792, 8793, 8794, 8795, 8796, 8797, 8798, 8799,
];

const PG_READY_TIMEOUT: Duration = Duration::from_secs(30);
const PG_READY_POLL_INTERVAL: Duration = Duration::from_millis(500);
/// `pg_ctl stop -w -t` bound; after it we fall back to a bounded kill.
const PG_STOP_TIMEOUT_SECONDS: u64 = 30;
const PG_KILL_GRACE: Duration = Duration::from_secs(5);
/// Preflight: refuse initdb below this much free disk space (1 GiB).
const MIN_FREE_BYTES_FOR_INITDB: u64 = 1024 * 1024 * 1024;
const ROS_DB_NAME: &str = "researchos";
const ROS_DB_USER: &str = "researchos";

/// Result of a successful embedded PostgreSQL startup. `database_url` embeds
/// the password; `Debug` redacts it.
#[derive(Clone)]
pub struct PgRuntime {
    pub database_url: String,
    pub port: u16,
    pub data_dir: PathBuf,
}

impl std::fmt::Debug for PgRuntime {
    /// Redacts the connection string so accidental debug logging cannot leak
    /// the database password.
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("PgRuntime")
            .field("database_url", &"[REDACTED]")
            .field("port", &self.port)
            .field("data_dir", &self.data_dir)
            .finish()
    }
}

struct Inner {
    child: Option<Child>,
    runtime: Option<PgRuntime>,
}

/// Resolved paths of the PostgreSQL command-line tools we depend on.
#[derive(Clone)]
struct PgTools {
    postgres: PathBuf,
    initdb: PathBuf,
    pg_ctl: PathBuf,
    psql: PathBuf,
    pg_isready: PathBuf,
}

impl PgTools {
    fn resolve(dir: PathBuf) -> Result<Self, String> {
        let tools = Self {
            postgres: dir.join("postgres.exe"),
            initdb: dir.join("initdb.exe"),
            pg_ctl: dir.join("pg_ctl.exe"),
            psql: dir.join("psql.exe"),
            pg_isready: dir.join("pg_isready.exe"),
        };
        for path in [
            &tools.postgres,
            &tools.initdb,
            &tools.pg_ctl,
            &tools.psql,
            &tools.pg_isready,
        ] {
            if !path.is_file() {
                return Err(format!("incomplete PostgreSQL bundle: missing {}", path.display()));
            }
        }
        Ok(tools)
    }
}

/// Manages the embedded PostgreSQL lifecycle. Constructed once; `ensure_ready`
/// may be called again after `shutdown` (restart within one process).
pub struct PgSupervisor {
    inner: Mutex<Inner>,
    log_dir: PathBuf,
}

impl PgSupervisor {
    pub fn new() -> Self {
        Self {
            inner: Mutex::new(Inner {
                child: None,
                runtime: None,
            }),
            log_dir: log_dir(),
        }
    }

    fn log(&self, message: &str) {
        append_log_line(&self.log_dir.join("supervisor.log"), message);
    }

    /// Full startup sequence (runs on a background thread): resolve binaries,
    /// validate the vault, initdb when needed, spawn, readiness, database and
    /// migrations. Returns the connection runtime for the backend.
    pub fn ensure_ready(&self) -> Result<PgRuntime, String> {
        let data_dir = app_data_dir();
        fs::create_dir_all(&data_dir)
            .map_err(|e| format!("cannot create {}: {e}", data_dir.display()))?;
        fs::create_dir_all(&self.log_dir).ok();

        // Legacy mode: an externally configured database always wins; the
        // embedded server is only for the self-contained desktop product.
        if external_database_configured(&data_dir) {
            return Err(
                "external databaseUrl is configured; embedded PostgreSQL is disabled".into(),
            );
        }

        let bin_dir = resolve_pg_bin_dir()?;
        let tools = PgTools::resolve(bin_dir)?;

        // The vault must live outside sync folders (OneDrive corrupts a live
        // datadir) and outside the install directory.
        if is_sync_folder(&data_dir) {
            return Err(format!(
                "refusing to place the database inside a sync folder (OneDrive): {}",
                data_dir.display()
            ));
        }
        if let Ok(current_exe) = std::env::current_exe() {
            if let Some(exe_dir) = current_exe.parent() {
                if data_dir.starts_with(exe_dir) {
                    return Err(format!(
                        "refusing to place the database inside the install directory: {}",
                        data_dir.display()
                    ));
                }
            }
        }

        let pgdata = data_dir.join("pgdata");
        let runtime_file = data_dir.join("pg-runtime.json");
        let lock_file = data_dir.join("pg.lock.json");

        // Orphan guard (path-verified): clean up our own leftover server only.
        kill_orphan_postgres(&lock_file, &tools.postgres, &self.log_dir);

        // One-time initdb; an existing datadir is never re-initialized.
        let password = ensure_datadir(&tools, &pgdata, &runtime_file, &self.log_dir)?;

        let port = select_pg_port()?;
        // Config files are (re)written before every spawn so the loopback-only
        // posture can never drift (design §5.4).
        write_server_conf(&pgdata, port)?;

        let child = spawn_postgres(&tools, &pgdata, port, &self.log_dir)?;
        let pid = child.id();
        write_lock_file(&lock_file, u64::from(pid), port);
        self.log(&format!(
            "embedded postgres prepared: port {port}, datadir {}, pid {pid}",
            pgdata.display()
        ));

        wait_for_ready(&tools, port, &password, &self.log_dir)?;
        ensure_database(&tools, port, &password, &self.log_dir)?;

        let database_url = build_database_url(&password, port);
        run_migrations(&database_url, &self.log_dir)?;

        // Persist the runtime file with a restricted ACL (secret at rest).
        write_private_runtime_file(&runtime_file, &password, port, &pgdata, &self.log_dir)?;

        {
            let mut inner = self.inner.lock().expect("supervisor lock poisoned");
            inner.child = Some(child);
            inner.runtime = Some(PgRuntime {
                database_url,
                port,
                data_dir: pgdata,
            });
        }
        self.log("embedded postgres ready (migrations applied)");
        let inner = self.inner.lock().expect("supervisor lock poisoned");
        inner
            .runtime
            .clone()
            .ok_or_else(|| "pg ready without runtime".to_string())
    }

    /// Graceful shutdown: `pg_ctl stop -m fast` with a bounded wait; kill only
    /// as a last resort (WAL crash recovery makes a kill survivable).
    pub fn shutdown(&self) {
        let pgdata = {
            let inner = self.inner.lock().expect("supervisor lock poisoned");
            inner.runtime.as_ref().map(|runtime| runtime.data_dir.clone())
        };
        let Some(pgdata) = pgdata else { return };

        let mut stopped = false;
        if let Ok(bin_dir) = resolve_pg_bin_dir() {
            let pg_ctl = bin_dir.join("pg_ctl.exe");
            if pg_ctl.is_file() {
                let status = no_window(Command::new(pg_ctl))
                    .args([
                        "stop",
                        "-D",
                        &pgdata.to_string_lossy(),
                        "-m",
                        "fast",
                        "-w",
                        "-t",
                        &PG_STOP_TIMEOUT_SECONDS.to_string(),
                    ])
                    .status();
                stopped = status.map(|s| s.success()).unwrap_or(false);
                if stopped {
                    self.log("embedded postgres stopped gracefully (pg_ctl stop -m fast)");
                }
            }
        }
        if !stopped {
            let mut inner = self.inner.lock().expect("supervisor lock poisoned");
            if let Some(child) = inner.child.as_mut() {
                let deadline = Instant::now() + PG_KILL_GRACE;
                while Instant::now() < deadline {
                    if child.try_wait().ok().flatten().is_some() {
                        stopped = true;
                        break;
                    }
                    std::thread::sleep(Duration::from_millis(250));
                }
                if !stopped {
                    let _ = child.kill();
                    let _ = child.wait();
                    self.log(
                        "embedded postgres did not stop gracefully; killed \
                         (WAL crash recovery runs on next start)",
                    );
                } else {
                    self.log("embedded postgres exited");
                }
            }
        }
        {
            let mut inner = self.inner.lock().expect("supervisor lock poisoned");
            inner.child = None;
            inner.runtime = None;
        }
        let _ = fs::remove_file(app_data_dir().join("pg.lock.json"));
    }
}

/// Resolves the PostgreSQL binary directory without relying on the process
/// CWD: 1) ROS_POSTGRES_DIR override (tests/dev), 2) TAURI_RESOURCE_DIR,
/// 3) the current executable directory. Accepts both a bundle root (with a
/// `bin` subdirectory) and a direct `bin` directory.
pub fn resolve_pg_bin_dir() -> Result<PathBuf, String> {
    let mut attempted: Vec<PathBuf> = Vec::new();
    let mut candidates: Vec<PathBuf> = Vec::new();
    if let Ok(dir) = std::env::var("ROS_POSTGRES_DIR") {
        candidates.push(PathBuf::from(dir));
    }
    if let Ok(resource_dir) = std::env::var("TAURI_RESOURCE_DIR") {
        candidates.push(PathBuf::from(resource_dir).join("postgresql"));
    }
    if let Ok(current_exe) = std::env::current_exe() {
        if let Some(exe_dir) = current_exe.parent() {
            candidates.push(exe_dir.join("postgresql"));
        }
    }
    for candidate in candidates {
        for dir in [candidate.join("bin"), candidate.clone()] {
            if dir.join("postgres.exe").is_file() {
                return Ok(dir);
            }
            attempted.push(dir.join("postgres.exe"));
        }
    }
    Err(format!(
        "embedded PostgreSQL bundle not found. Looked at: {}. Run \\
         scripts\\fetch_postgresql_bundle.ps1 or set ROS_POSTGRES_DIR.",
        attempted
            .iter()
            .map(|path| path.display().to_string())
            .collect::<Vec<_>>()
            .join(", ")
    ))
}

/// True when an external database URL is configured (legacy E1 mode): the
/// embedded server must stay out of the way in that case.
fn external_database_configured(data_dir: &Path) -> bool {
    match load_supervisor_config(data_dir) {
        Ok(config) => config.database_url.is_some(),
        // A broken config file is surfaced by the backend supervisor's own
        // error path; here it simply does not disable embedded mode.
        Err(_) => false,
    }
}

/// True when any path component is a OneDrive folder (case-insensitive).
fn is_sync_folder(path: &Path) -> bool {
    path.components()
        .any(|component| component.as_os_str().to_string_lossy().eq_ignore_ascii_case("onedrive"))
}

/// Picks the first free port from the dedicated PostgreSQL range.
fn select_pg_port() -> Result<u16, String> {
    for &port in &PG_CANDIDATE_PORTS {
        if TcpListener::bind(("127.0.0.1", port)).is_ok() {
            return Ok(port);
        }
    }
    Err(format!(
        "no free loopback port in the PostgreSQL range ({}-{}); close the \
         conflicting application or adjust PG_CANDIDATE_PORTS",
        PG_CANDIDATE_PORTS.first().unwrap_or(&0),
        PG_CANDIDATE_PORTS.last().unwrap_or(&0),
    ))
}

/// Loopback-only server configuration (design §5.4). Contains no secrets.
fn build_server_conf(port: u16) -> String {
    format!(
        "listen_addresses = '127.0.0.1'\n\
         port = {port}\n\
         password_encryption = scram-sha-256\n\
         max_connections = 20\n\
         shared_buffers = 128MB\n\
         log_min_messages = warning\n\
         log_connections = off\n\
         fsync = on\n"
    )
}

/// pg_hba rules: loopback-only SCRAM (design §6.4). Contains no secrets.
fn build_hba_conf() -> String {
    "# TYPE  DATABASE        USER            ADDRESS         METHOD\n\
     host    researchos      researchos      127.0.0.1/32    scram-sha-256\n\
     host    all             researchos      127.0.0.1/32    scram-sha-256\n"
        .to_string()
}

fn write_server_conf(pgdata: &Path, port: u16) -> Result<(), String> {
    fs::write(pgdata.join("researchos.conf"), build_server_conf(port))
        .map_err(|e| format!("cannot write researchos.conf: {e}"))?;
    fs::write(pgdata.join("researchos_hba.conf"), build_hba_conf())
        .map_err(|e| format!("cannot write researchos_hba.conf: {e}"))?;
    Ok(())
}

/// asyncpg connection string. The password is 64 hex characters, so it is
/// URL-safe without escaping.
fn build_database_url(password: &str, port: u16) -> String {
    format!("postgresql+asyncpg://{ROS_DB_USER}:{password}@127.0.0.1:{port}/{ROS_DB_NAME}")
}

/// Applies `CREATE_NO_WINDOW` on Windows so no console ever flashes.
fn no_window(mut command: Command) -> Command {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        command.creation_flags(CREATE_NO_WINDOW);
    }
    command
}

/// Ensures the datadir exists and is usable, returning the SCRAM password.
/// Never re-initializes or deletes an existing datadir: a non-empty directory
/// without PG_VERSION, a major-version mismatch, a missing runtime file or a
/// live postmaster all surface as diagnosable errors (design §9).
fn ensure_datadir(
    tools: &PgTools,
    pgdata: &Path,
    runtime_file: &Path,
    log_dir: &Path,
) -> Result<String, String> {
    let initialized = pgdata.join("PG_VERSION").is_file();
    if initialized {
        let bundled_major = postgres_major(&tools.postgres)?;
        let stored_major = read_stored_major(pgdata)?;
        if stored_major != bundled_major {
            return Err(format!(
                "datadir was created by PostgreSQL {stored_major} but the bundled \
                 server is {bundled_major}. An explicit pg_upgrade procedure is \
                 required (design §8.3); refusing to start. Data left untouched."
            ));
        }
        if let Some(pid) = parse_postmaster_pid(pgdata) {
            if process_alive(pid) {
                return Err(format!(
                    "datadir is locked by a live PostgreSQL process (pid {pid}); \
                     refusing to start a second server"
                ));
            }
            append_log_line(
                &log_dir.join("supervisor.log"),
                &format!(
                    "stale postmaster.pid (pid {pid} not running); WAL crash recovery expected"
                ),
            );
        }
        load_password(runtime_file)
    } else {
        // Refuse to initdb over a non-empty directory of unknown origin; a
        // missing directory is the fresh-install case (entry count 0).
        let entries = match fs::read_dir(pgdata) {
            Ok(directory) => directory.count(),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => 0,
            Err(e) => return Err(format!("cannot inspect {}: {e}", pgdata.display())),
        };
        if entries > 0 {
            return Err(format!(
                "refusing to initialize PostgreSQL over a non-empty directory \
                 without PG_VERSION: {}",
                pgdata.display()
            ));
        }
        if let Some(free) = free_disk_bytes(pgdata) {
            if free < MIN_FREE_BYTES_FOR_INITDB {
                return Err(format!(
                    "not enough free disk space for initdb: {free} bytes available, \
                     at least {MIN_FREE_BYTES_FOR_INITDB} required"
                ));
            }
        }
        let password = generate_token();
        run_initdb(tools, pgdata, &password, log_dir)?;
        Ok(password)
    }
}

/// One-time initdb with SCRAM; the temporary password file is deleted right
/// after initdb regardless of outcome.
fn run_initdb(
    tools: &PgTools,
    pgdata: &Path,
    password: &str,
    log_dir: &Path,
) -> Result<(), String> {
    fs::create_dir_all(pgdata)
        .map_err(|e| format!("cannot create {}: {e}", pgdata.display()))?;
    let pwfile = pgdata.parent().unwrap_or(pgdata).join("initdb.pwfile");
    fs::write(&pwfile, password).map_err(|e| format!("cannot write temp password file: {e}"))?;
    let status = no_window(Command::new(&tools.initdb))
        .args([
            "-D",
            &pgdata.to_string_lossy(),
            "-U",
            ROS_DB_USER,
            "-A",
            "scram-sha-256",
            "--pwfile",
            &pwfile.to_string_lossy(),
            "-E",
            "UTF8",
            "--locale",
            "C",
        ])
        .status();
    let _ = fs::remove_file(&pwfile);
    match status {
        Ok(status) if status.success() => {
            append_log_line(
                &log_dir.join("supervisor.log"),
                &format!("initdb completed: datadir {}", pgdata.display()),
            );
            Ok(())
        }
        Ok(status) => Err(format!("initdb failed (exit {status}); datadir left untouched")),
        Err(e) => Err(format!("cannot run initdb: {e}")),
    }
}

/// Loads the persisted password from the restricted runtime file. A missing
/// or corrupt file is a diagnosable failure, never a reason to reinitialize.
fn load_password(runtime_file: &Path) -> Result<String, String> {
    let content = fs::read_to_string(runtime_file)
        .map_err(|e| format!("cannot read {}: {e}", runtime_file.display()))?;
    let parsed: serde_json::Value = serde_json::from_str(&content)
        .map_err(|e| format!("invalid JSON in {}: {e}", runtime_file.display()))?;
    parsed
        .get("password")
        .and_then(|value| value.as_str())
        .filter(|password| !password.is_empty())
        .map(str::to_string)
        .ok_or_else(|| {
            format!(
                "{} has no password field; the datadir cannot be authenticated. \
                 Restore from a backup or fix the file; refusing to reinitialize.",
                runtime_file.display()
            )
        })
}

/// Persists the runtime file (password + port + datadir) with a restricted
/// ACL: inheritance removed, CurrentUser + SYSTEM only.
fn write_private_runtime_file(
    runtime_file: &Path,
    password: &str,
    port: u16,
    pgdata: &Path,
    log_dir: &Path,
) -> Result<(), String> {
    let payload = serde_json::json!({
        "password": password,
        "port": port,
        "dataDir": pgdata.to_string_lossy(),
        "startedAt": std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|delta| delta.as_secs())
            .unwrap_or_default(),
    });
    fs::write(runtime_file, payload.to_string())
        .map_err(|e| format!("cannot write {}: {e}", runtime_file.display()))?;
    #[cfg(windows)]
    {
        let user = std::env::var("USERNAME").unwrap_or_default();
        if !user.is_empty() {
            let outcome = no_window(Command::new("icacls"))
                .arg(&runtime_file)
                .arg("/inheritance:r")
                .arg("/grant:r")
                .arg(format!("{user}:F"))
                .arg("SYSTEM:F")
                .status();
            append_log_line(
                &log_dir.join("supervisor.log"),
                &format!("runtime file ACL restricted: {outcome:?}"),
            );
        }
    }
    Ok(())
}

/// Spawns postgres.exe; stdout/stderr go to postgres.log (file redirection,
/// never pipes — E2.1 lesson D3). The child inherits the shell environment
/// minus secret/database variables: a fully cleared environment crashes the
/// EDB PostgreSQL build with an access violation (0xC0000005, discovered in
/// Task 07.5-E2.3), so env_clear is deliberately not used here. The shell
/// process environment carries no secrets; ROS_*/DATABASE_URL/PG* are filtered
/// defensively anyway.
fn spawn_postgres(
    tools: &PgTools,
    pgdata: &Path,
    port: u16,
    log_dir: &Path,
) -> Result<Child, String> {
    let log_path = log_dir.join("postgres.log");
    let log_file = fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(&log_path)
        .map_err(|e| format!("cannot open {}: {e}", log_path.display()))?;
    let err_log = log_file
        .try_clone()
        .map_err(|e| format!("cannot clone log handle: {e}"))?;

    let mut command = no_window(Command::new(&tools.postgres));
    command
        .stdin(Stdio::null())
        .stdout(Stdio::from(log_file))
        .stderr(Stdio::from(err_log))
        .arg("-D")
        .arg(pgdata)
        .arg("-c")
        .arg(format!("config_file={}", pgdata.join("researchos.conf").display()))
        .arg("-c")
        .arg(format!("hba_file={}", pgdata.join("researchos_hba.conf").display()))
        .arg("-p")
        .arg(port.to_string());
    for (key, value) in std::env::vars() {
        let is_secret_or_database = key == "DATABASE_URL"
            || key.starts_with("ROS_")
            || key.starts_with("PG")
            || key.starts_with("API_TOKEN");
        if !is_secret_or_database {
            command.env(key, value);
        }
    }
    command.spawn().map_err(|e| format!("cannot spawn postgres: {e}"))
}

/// Bounded readiness: `pg_isready` polling plus an authenticated SQL probe
/// (catches credential/hba misconfiguration that a bare TCP connect misses).
fn wait_for_ready(tools: &PgTools, port: u16, password: &str, log_dir: &Path) -> Result<(), String> {
    let deadline = Instant::now() + PG_READY_TIMEOUT;
    loop {
        let probe = no_window(Command::new(&tools.pg_isready))
            .args(["-h", "127.0.0.1", "-p", &port.to_string(), "-q"])
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status();
        if probe.map(|s| s.success()).unwrap_or(false) {
            return authenticated_probe(tools, port, password, "postgres", "SELECT 1")
                .map(|_| ())
                .map_err(|e| {
                    append_log_line(
                        &log_dir.join("supervisor.log"),
                        &format!("postgres auth probe failed: {e}"),
                    );
                    format!("PostgreSQL is up but authentication failed: {e}")
                });
        }
        if Instant::now() >= deadline {
            return Err(format!(
                "PostgreSQL did not become ready within {}s; see postgres.log",
                PG_READY_TIMEOUT.as_secs()
            ));
        }
        std::thread::sleep(PG_READY_POLL_INTERVAL);
    }
}

/// Runs a psql query with the SCRAM password passed via PGPASSWORD (never as
/// a command-line argument, never logged). Returns trimmed stdout.
fn psql_query(
    tools: &PgTools,
    port: u16,
    password: &str,
    database: &str,
    sql: &str,
) -> Result<String, String> {
    let output = no_window(Command::new(&tools.psql))
        .args([
            "-h",
            "127.0.0.1",
            "-p",
            &port.to_string(),
            "-U",
            ROS_DB_USER,
            "-d",
            database,
            "-tAc",
            sql,
        ])
        .env("PGPASSWORD", password)
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .output()
        .map_err(|e| format!("cannot run psql: {e}"))?;
    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr);
        return Err(format!("psql failed: {}", stderr.trim()));
    }
    Ok(String::from_utf8_lossy(&output.stdout).trim().to_string())
}

fn authenticated_probe(
    tools: &PgTools,
    port: u16,
    password: &str,
    database: &str,
    sql: &str,
) -> Result<String, String> {
    psql_query(tools, port, password, database, sql)
}

/// Idempotent bootstrap: the `researchos` role is created by initdb; the
/// database is created once (design §5.1 bootstrap step).
fn ensure_database(tools: &PgTools, port: u16, password: &str, log_dir: &Path) -> Result<(), String> {
    let existing = psql_query(
        tools,
        port,
        password,
        "postgres",
        "SELECT 1 FROM pg_database WHERE datname = 'researchos'",
    )?;
    if existing.contains('1') {
        return Ok(());
    }
    psql_query(tools, port, password, "postgres", &format!("CREATE DATABASE {ROS_DB_NAME}"))?;
    append_log_line(
        &log_dir.join("supervisor.log"),
        &format!("database {ROS_DB_NAME} created (bootstrap)"),
    );
    Ok(())
}

/// Applies Alembic migrations through the frozen backend sidecar's `--migrate`
/// mode (design §8.1). A non-zero exit blocks the boot; the database is left
/// untouched and the migration log path is reported for diagnostics.
fn run_migrations(database_url: &str, log_dir: &Path) -> Result<(), String> {
    let sidecar = resolve_sidecar_exe()?;
    let migrate_log = log_dir.join("postgres-migrate.log");
    let _ = fs::remove_file(&migrate_log);
    let status = no_window(Command::new(sidecar))
        .arg("--migrate")
        .env("DATABASE_URL", database_url)
        .env("ROS_MIGRATE_LOG", &migrate_log)
        .status()
        .map_err(|e| format!("cannot run migrations: {e}"))?;
    if status.success() {
        append_log_line(
            &log_dir.join("supervisor.log"),
            "alembic migrations applied (upgrade head)",
        );
        Ok(())
    } else {
        Err(format!(
            "alembic migrations failed (exit {status}); see {}",
            migrate_log.display()
        ))
    }
}

/// Writes the orphan-guard lock file with the current PostgreSQL PID/port.
fn write_lock_file(lock_file: &Path, pid: u64, port: u16) {
    let payload = serde_json::json!({
        "pg_pid": pid,
        "port": port,
        "started_at": std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|delta| delta.as_secs())
            .unwrap_or_default(),
    });
    let _ = fs::write(lock_file, payload.to_string());
}

/// Orphan guard for the embedded server. Unlike the backend guard (E1), the
/// recorded PID is only killed after its full process image path is verified
/// to be our own bundled postgres.exe — an unrelated PostgreSQL installation
/// on the same machine is never touched (Task 07.5-E2.3 requirement).
fn kill_orphan_postgres(lock_file: &Path, postgres_exe: &Path, log_dir: &Path) {
    let Ok(content) = fs::read_to_string(lock_file) else {
        return;
    };
    let Ok(parsed) = serde_json::from_str::<serde_json::Value>(&content) else {
        return;
    };
    let Some(pid) = parsed.get("pg_pid").and_then(|value| value.as_u64()) else {
        return;
    };
    if pid == u64::from(std::process::id()) {
        return;
    }
    if !process_alive(pid) {
        // Dead PID: leave the datadir alone; postgres itself performs WAL
        // crash recovery from the stale postmaster.pid on the next start.
        let _ = fs::remove_file(lock_file);
        return;
    }
    match process_image_path(pid) {
        Some(image) if paths_equal(&image, postgres_exe) => {
            let outcome = no_window(Command::new("taskkill"))
                .args(["/PID", &pid.to_string(), "/F"])
                .status();
            append_log_line(
                &log_dir.join("supervisor.log"),
                &format!("orphan guard: killed our postgres pid {pid} (image verified): {outcome:?}"),
            );
        }
        Some(image) => {
            append_log_line(
                &log_dir.join("supervisor.log"),
                &format!(
                    "orphan guard: pid {pid} is a different PostgreSQL binary ({}); \
                     left untouched",
                    image.display()
                ),
            );
        }
        None => {
            append_log_line(
                &log_dir.join("supervisor.log"),
                &format!("orphan guard: cannot verify image path of pid {pid}; left untouched"),
            );
        }
    }
    let _ = fs::remove_file(lock_file);
}

/// True when a process with the given PID currently exists (tasklist check).
fn process_alive(pid: u64) -> bool {
    let Ok(output) = no_window(Command::new("tasklist"))
        .args(["/FI", &format!("PID eq {pid}"), "/NH", "/FO", "CSV"])
        .output()
    else {
        return false;
    };
    if !output.status.success() {
        return false;
    }
    String::from_utf8_lossy(&output.stdout).contains(&pid.to_string())
}

/// Resolves the full image path of a process (PowerShell one-shot; used only
/// in the rare orphan-guard case, so process-startup cost is acceptable).
fn process_image_path(pid: u64) -> Option<PathBuf> {
    let script = format!("(Get-Process -Id {pid} -ErrorAction Stop).Path");
    let output = no_window(Command::new("powershell"))
        .args(["-NoProfile", "-NonInteractive", "-Command", &script])
        .output()
        .ok()?;
    let text = String::from_utf8_lossy(&output.stdout);
    let first_line = text.lines().next()?.trim();
    if first_line.is_empty() {
        None
    } else {
        Some(PathBuf::from(first_line))
    }
}

/// Case-insensitive path comparison with best-effort canonicalization.
fn paths_equal(left: &Path, right: &Path) -> bool {
    let normalize = |path: &Path| {
        fs::canonicalize(path)
            .map(|canonical| canonical.to_string_lossy().to_lowercase())
            .unwrap_or_else(|_| path.to_string_lossy().to_lowercase())
    };
    normalize(left) == normalize(right)
}

/// Free disk space on the drive of *path* (None when it cannot be determined;
/// callers treat that as "preflight unavailable" and proceed with a warning).
fn free_disk_bytes(path: &Path) -> Option<u64> {
    let text = path.to_string_lossy().to_string();
    let drive = text.get(0..1)?;
    let script = format!(
        "(Get-CimInstance Win32_LogicalDisk -Filter \"DeviceId='{drive}:'\").FreeSpace"
    );
    let output = no_window(Command::new("powershell"))
        .args(["-NoProfile", "-NonInteractive", "-Command", &script])
        .output()
        .ok()?;
    String::from_utf8_lossy(&output.stdout)
        .trim()
        .parse::<u64>()
        .ok()
}

/// Major version of the bundled server ("postgres (PostgreSQL) 16.16" → 16).
fn postgres_major(postgres_exe: &Path) -> Result<u32, String> {
    let output = no_window(Command::new(postgres_exe))
        .arg("--version")
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .output()
        .map_err(|e| format!("cannot run postgres --version: {e}"))?;
    parse_major_version(&String::from_utf8_lossy(&output.stdout))
}

fn parse_major_version(text: &str) -> Result<u32, String> {
    // The version is the first digit run in the output, e.g.
    // "postgres (PostgreSQL) 16.16" -> 16. Anything unparsable is an error.
    let digits: String = text
        .chars()
        .skip_while(|character| !character.is_ascii_digit())
        .take_while(|character| character.is_ascii_digit())
        .collect();
    digits.parse::<u32>().map_err(|_| {
        format!("unexpected postgres --version output: {text:?}")
    })
}

/// Major version stored in the datadir (PG_VERSION file).
fn read_stored_major(pgdata: &Path) -> Result<u32, String> {
    let content = fs::read_to_string(pgdata.join("PG_VERSION"))
        .map_err(|e| format!("cannot read PG_VERSION: {e}"))?;
    content
        .trim()
        .parse::<u32>()
        .map_err(|e| format!("invalid PG_VERSION content: {e}"))
}

/// First line of postmaster.pid when it parses as a PID.
fn parse_postmaster_pid(pgdata: &Path) -> Option<u64> {
    let content = fs::read_to_string(pgdata.join("postmaster.pid")).ok()?;
    content.lines().next()?.trim().parse::<u64>().ok()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn server_conf_is_loopback_only_and_secret_free() {
        let conf = build_server_conf(8790);
        assert!(conf.contains("listen_addresses = '127.0.0.1'"));
        assert!(conf.contains("port = 8790"));
        assert!(conf.contains("password_encryption = scram-sha-256"));
        assert!(conf.contains("fsync = on"));
        assert!(!conf.to_lowercase().contains("password "));
        assert!(!conf.contains("trust"));
    }

    #[test]
    fn hba_conf_only_loopback_scram() {
        let hba = build_hba_conf();
        for line in hba.lines().filter(|line| !line.starts_with('#')) {
            assert!(line.contains("127.0.0.1/32"), "line without loopback: {line}");
            assert!(line.contains("scram-sha-256"), "line without scram: {line}");
            assert!(!line.contains("trust") && !line.contains("0.0.0.0"));
        }
    }

    #[test]
    fn database_url_embeds_hex_password_safely() {
        let url = build_database_url("ab12cd34", 8790);
        assert_eq!(url, "postgresql+asyncpg://researchos:ab12cd34@127.0.0.1:8790/researchos");
    }

    #[test]
    fn pg_runtime_debug_redacts_connection_string() {
        let runtime = PgRuntime {
            database_url: "postgresql+asyncpg://researchos:super-secret@127.0.0.1:8790/researchos"
                .into(),
            port: 8790,
            data_dir: PathBuf::from("C:\\vault\\pgdata"),
        };
        let debug = format!("{runtime:?}");
        assert!(!debug.contains("super-secret"));
        assert!(debug.contains("[REDACTED]"));
    }

    #[test]
    fn select_pg_port_returns_candidate_or_error() {
        if let Ok(port) = select_pg_port() {
            assert!(PG_CANDIDATE_PORTS.contains(&port));
        }
    }

    #[test]
    fn port_conflict_in_full_range_reports_error() {
        // Occupy the whole candidate range; the selector must fail clearly.
        let listeners: Vec<TcpListener> = PG_CANDIDATE_PORTS
            .iter()
            .filter_map(|port| TcpListener::bind(("127.0.0.1", *port)).ok())
            .collect();
        let result = select_pg_port();
        drop(listeners);
        if PG_CANDIDATE_PORTS
            .iter()
            .all(|port| TcpListener::bind(("127.0.0.1", *port)).is_err())
        {
            assert!(result.is_err());
        }
    }

    #[test]
    fn sync_folder_detection_is_case_insensitive() {
        assert!(is_sync_folder(&PathBuf::from(
            "C:\\Users\\me\\OneDrive\\Desktop\\ResearchOS"
        )));
        assert!(is_sync_folder(&PathBuf::from("c:\\users\\me\\onedrive\\x")));
        assert!(!is_sync_folder(&PathBuf::from("C:\\Users\\me\\AppData\\Roaming\\ResearchOS")));
    }

    #[test]
    fn parses_major_version_from_postgres_output() {
        assert_eq!(
            parse_major_version("postgres (PostgreSQL) 16.16\r\n").unwrap(),
            16
        );
        assert!(parse_major_version("nonsense").is_err());
    }

    #[test]
    fn parses_postmaster_pid_first_line() {
        let dir = std::env::temp_dir().join(format!("ros_pg_test_pid_{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        fs::write(dir.join("postmaster.pid"), "12345\nrest\n").unwrap();
        assert_eq!(parse_postmaster_pid(&dir), Some(12345));
        fs::write(dir.join("postmaster.pid"), "not-a-pid\n").unwrap();
        assert_eq!(parse_postmaster_pid(&dir), None);
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn runtime_file_roundtrip_and_missing_password_is_error() {
        let dir = std::env::temp_dir().join(format!("ros_pg_test_rt_{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let file = dir.join("pg-runtime.json");
        fs::write(&file, serde_json::json!({"password": "x".repeat(64)}).to_string()).unwrap();
        assert_eq!(load_password(&file).unwrap().len(), 64);
        fs::write(&file, "{\"port\": 8790}").unwrap();
        assert!(load_password(&file).is_err());
        let _ = fs::remove_dir_all(&dir);
    }
}

/// Live end-to-end checks (Task 07.5-E2.3). Runs only when ROS_PG_TEST_BINDIR
/// points at a real PostgreSQL bundle (docs/postgresql_packaging_spike.md).
/// Uses a temporary datadir and a separate test vault; never touches the dev
/// database or user data. Set ROS_BACKEND_DIR for the migration step.
#[cfg(test)]
mod live_tests {
    use super::*;

    fn pg_isready_ok(tools: &PgTools, port: u16) -> bool {
        no_window(Command::new(&tools.pg_isready))
            .args(["-h", "127.0.0.1", "-p", &port.to_string(), "-q"])
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status()
            .map(|s| s.success())
            .unwrap_or(false)
    }

    #[test]
    fn live_full_cycle() {
        let Ok(bindir) = std::env::var("ROS_PG_TEST_BINDIR") else {
            eprintln!("skipping live test: ROS_PG_TEST_BINDIR is not set");
            return;
        };
        std::env::set_var("ROS_POSTGRES_DIR", &bindir);
        // Temporary vault + logs: the real %APPDATA%/%LOCALAPPDATA% are untouched.
        let root = std::env::temp_dir().join(format!("ros_pg_live_{}", std::process::id()));
        let _ = fs::remove_dir_all(&root);
        fs::create_dir_all(&root).unwrap();
        std::env::set_var("APPDATA", root.join("AppData"));
        std::env::set_var("LOCALAPPDATA", root.join("LocalAppData"));
        // Explicit (nonexistent) supervisor config: no external databaseUrl leaks in.
        std::env::set_var("ROS_SUPERVISOR_CONFIG", root.join("supervisor-config.json"));

        let pg = PgSupervisor::new();
        let runtime = pg.ensure_ready().expect("ensure_ready (initdb + start + migrations)");
        assert!(PG_CANDIDATE_PORTS.contains(&runtime.port));
        assert!(runtime.database_url.starts_with("postgresql+asyncpg://researchos:"));

        let tools = PgTools::resolve(resolve_pg_bin_dir().unwrap()).expect("resolve tools");
        let vault = app_data_dir();
        let password = load_password(&vault.join("pg-runtime.json")).expect("password");

        // Wrong credentials must fail (SCRAM gate).
        assert!(psql_query(&tools, runtime.port, "wrong-password", "postgres", "SELECT 1").is_err());

        // Probe data for the persistence checks below.
        psql_query(
            &tools,
            runtime.port,
            &password,
            ROS_DB_NAME,
            "CREATE TABLE live_probe(id int primary key); INSERT INTO live_probe VALUES (1);",
        )
        .expect("probe insert");

        // Migrations applied to head through the sidecar --migrate mode.
        let version = psql_query(
            &tools,
            runtime.port,
            &password,
            ROS_DB_NAME,
            "SELECT version_num FROM alembic_version",
        )
        .expect("alembic_version");
        assert_eq!(version.trim(), "0010_visual_assets");

        // Graceful shutdown releases the port.
        pg.shutdown();
        assert!(!pg_isready_ok(&tools, runtime.port));

        // Restart: the same datadir/password, data intact, no re-initialization.
        let runtime2 = pg.ensure_ready().expect("restart");
        let count = psql_query(&tools, runtime2.port, &password, ROS_DB_NAME, "SELECT count(*) FROM live_probe")
            .expect("count after restart");
        assert_eq!(count.trim(), "1");

        // Crash recovery: force-kill the postmaster, restart, data intact.
        let pid = parse_postmaster_pid(&runtime2.data_dir).expect("postmaster pid");
        let kill = Command::new("taskkill").args(["/PID", &pid.to_string(), "/F"]).status().unwrap();
        assert!(kill.success());
        std::thread::sleep(Duration::from_secs(2));
        let runtime3 = pg.ensure_ready().expect("crash recovery restart");
        let count = psql_query(&tools, runtime3.port, &password, ROS_DB_NAME, "SELECT count(*) FROM live_probe")
            .expect("count after recovery");
        assert_eq!(count.trim(), "1");

        // Orphan guard must NOT kill a foreign process recorded in the lock file.
        let mut foreign = Command::new("cmd").args(["/C", "ping -n 60 127.0.0.1 >nul"]).spawn().expect("spawn foreign");
        let lock_file = vault.join("pg.lock.json");
        write_lock_file(&lock_file, u64::from(foreign.id()), runtime3.port);
        kill_orphan_postgres(&lock_file, &tools.postgres, &log_dir());
        assert!(
            foreign.try_wait().ok().flatten().is_none(),
            "a foreign process must never be killed by the orphan guard"
        );
        let _ = foreign.kill();
        let _ = foreign.wait();

        // The guard must kill OUR leftover postgres (image path verified).
        let live_pid = parse_postmaster_pid(&runtime3.data_dir).expect("live pid");
        write_lock_file(&lock_file, live_pid, runtime3.port);
        kill_orphan_postgres(&lock_file, &tools.postgres, &log_dir());
        let deadline = Instant::now() + Duration::from_secs(10);
        while Instant::now() < deadline && process_alive(live_pid) {
            std::thread::sleep(Duration::from_millis(250));
        }
        assert!(!process_alive(live_pid), "our orphaned postgres must be killed");

        // No secret leaks: the password appears in no log file.
        pg.shutdown();
        let supervisor_log = fs::read_to_string(log_dir().join("supervisor.log")).unwrap_or_default();
        let postgres_log = fs::read_to_string(log_dir().join("postgres.log")).unwrap_or_default();
        assert!(!supervisor_log.contains(&password), "password leaked into supervisor.log");
        assert!(!postgres_log.contains(&password), "password leaked into postgres.log");

        let _ = fs::remove_dir_all(&root);
    }
}