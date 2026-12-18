/// Desktop application entry point (Tauri 2 shell + backend supervisor).
///
/// The shell supervises the frozen ResearchOS backend (Task 07.5-E1) and,
/// since Task 07.5-E2.3, an embedded PostgreSQL server:
/// - a single-instance lock prevents two supervisors racing over the same
///   backend, database and storage;
/// - the embedded PostgreSQL starts first (initdb/start/migrations); when no
///   bundle is present or an external databaseUrl is configured, the legacy
///   E1 behaviour applies and the backend uses its configured database;
/// - the backend sidecar is started on a background thread with an isolated
///   loopback-only environment and a per-run API token;
/// - the frontend receives the runtime configuration through the
///   `get_runtime_config` / `get_backend_state` commands only after the
///   backend passes its readiness probe;
/// - closing the window shuts the backend down gracefully first (signal file,
///   bounded wait, kill as a last resort), then stops PostgreSQL
///   (`pg_ctl stop -m fast`): backend -> workers drain -> PostgreSQL.
mod pg_supervisor;
mod supervisor;

use std::sync::Arc;

use tauri::Manager;

pub fn run() {
    // One supervisor instance for the whole machine: the lock is held for
    // the lifetime of the process; a second launch focuses the first window.
    let supervisor = Arc::new(supervisor::BackendSupervisor::new());
    let pg_supervisor = Arc::new(pg_supervisor::PgSupervisor::new());
    let supervisor_for_setup = supervisor.clone();
    let pg_for_setup = pg_supervisor.clone();

    let builder = tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _argv, _cwd| {
            if let Some(window) = app.get_webview_window("main") {
                let _ = window.unminimize();
                let _ = window.set_focus();
            }
        }))
        .setup(move |app| {
            // Expose the Tauri resource directory to the sidecar resolver so
            // packaged installs find the bundled backend without CWD.
            if let Ok(resource_dir) = app.path().resource_dir() {
                std::env::set_var("TAURI_RESOURCE_DIR", resource_dir);
            }
            app.manage(supervisor::SupervisorHub(supervisor_for_setup.clone()));
            // Startup (embedded PostgreSQL, migrations, backend readiness)
            // runs off the main thread so the window stays responsive; the
            // frontend learns the state through the get_backend_state/
            // get_runtime_config commands.
            std::thread::spawn(move || {
                // Order per docs/embedded_postgresql_design.md §4.1:
                // PostgreSQL -> migrations -> backend.
                match pg_for_setup.ensure_ready() {
                    Ok(runtime) => {
                        // The backend supervisor picks this up through its
                        // existing DATABASE_URL environment contract.
                        std::env::set_var("DATABASE_URL", &runtime.database_url);
                    }
                    Err(error) => {
                        // No bundled PostgreSQL (or an externally configured
                        // database): keep the legacy E1 behaviour and let the
                        // backend supervisor resolve its own DATABASE_URL.
                        supervisor::append_log_line(
                            &supervisor::log_dir().join("supervisor.log"),
                            &format!("embedded PostgreSQL skipped: {error}"),
                        );
                    }
                }
                supervisor_for_setup.start();
            });
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            supervisor::get_runtime_config,
            supervisor::get_backend_state
        ]);

    let app = builder
        .build(tauri::generate_context!())
        .expect("error while building the ResearchOS desktop shell");

    // `App::run` never returns: it calls `std::process::exit` directly when the
    // event loop ends, which would orphan the backend. `run_return` hands the
    // exit code back so the graceful backend shutdown can run first
    // (Task 07.5-E2.1 defect fix).
    let exit_code = app.run_return(|_app_handle, _event| {});

    // The event loop has finished (window closed / app exited): stop the
    // backend gracefully first (workers drain), then the embedded PostgreSQL
    // (Task 07.5-E2.3 shutdown order).
    supervisor.shutdown();
    pg_supervisor.shutdown();

    std::process::exit(exit_code);
}
