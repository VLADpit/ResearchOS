/// Desktop application entry point.
///
/// The shell is intentionally minimal for the first Tauri stage: no plugins,
/// no shell/filesystem/process capabilities, no custom commands. All
/// application logic stays in the existing React frontend; the backend is a
/// separate local process that is not packaged by this stage.
pub fn run() {
    tauri::Builder::default().run(tauri::generate_context!());
}