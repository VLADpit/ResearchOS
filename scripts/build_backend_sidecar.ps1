# Builds the ResearchOS backend as a PyInstaller one-folder sidecar that the
# Tauri shell launches as a child process (Task 07.5-E1).
#
# Prerequisites:
#   - Project venv synchronized (uv sync --locked).
#   - Internet access on first run (PyInstaller is fetched ephemerally via
#     `uv run --with pyinstaller`; pyproject.toml/uv.lock stay untouched).
#
# Output:
#   frontend\src-tauri\sidecar\researchos-backend\researchos-backend.exe
#   frontend\src-tauri\sidecar\researchos-backend\_internal\...
#
# Key findings from Task 07.5-E0.1 encoded here:
#   1. One-folder mode is preferred for Tauri sidecar integration.
#   2. pypdf dist-info must be bundled explicitly or
#      importlib.metadata.version("pypdf") raises PackageNotFoundError.
#   3. The freeze entry (scripts/freeze_entry.py) avoids relative-import
#      failures of researchos.main when frozen.
#
# Task 07.5-E2.3 addition: alembic.ini + the alembic/ directory are bundled
# so `researchos-backend.exe --migrate` can apply migrations at desktop boot
# (docs/embedded_postgresql_design.md §8.1).
#
# Run from the repository root:
#   powershell -ExecutionPolicy Bypass -File scripts\build_backend_sidecar.ps1

$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

$SidecarRoot = Join-Path $RepoRoot "frontend\src-tauri\sidecar"
$DistPath = $SidecarRoot
$WorkPath = Join-Path $RepoRoot "build\pyinstaller"

# pypdf dist-info location inside the project venv (version-agnostic glob).
$PypdfDistInfo = Get-ChildItem -Path (Join-Path $RepoRoot ".venv\Lib\site-packages") `
    -Directory -Filter "pypdf-*.dist-info" |
    Select-Object -First 1
if (-not $PypdfDistInfo) {
    throw "pypdf dist-info not found in .venv\Lib\site-packages. Run 'uv sync --locked' first."
}

Write-Host "Building backend sidecar (one-folder) into $DistPath ..."

uv run --with pyinstaller pyinstaller `
    --name researchos-backend `
    --onedir --noconsole --noconfirm `
    --paths (Join-Path $RepoRoot "src") `
    --hidden-import pypdf `
    --add-data "$($PypdfDistInfo.FullName);$($PypdfDistInfo.Name)" `
    --add-data (Join-Path $RepoRoot "alembic;alembic") `
    --add-data (Join-Path $RepoRoot "alembic.ini;.") `
    --distpath $DistPath `
    --workpath $WorkPath `
    --specpath $WorkPath `
    --clean (Join-Path $RepoRoot "scripts\freeze_entry.py")

$Exe = Join-Path $DistPath "researchos-backend\researchos-backend.exe"
if (-not (Test-Path $Exe)) {
    throw "Sidecar build failed: $Exe not found."
}

Write-Host ""
Write-Host "Sidecar built: $Exe"
Write-Host "The Tauri supervisor resolves it via ROS_BACKEND_DIR or"
Write-Host "frontend\src-tauri\sidecar\researchos-backend by default."