# Builds the minimal embedded PostgreSQL 16 server bundle for the ResearchOS
# desktop product (Task 07.5-E2.3; docs/embedded_postgresql_design.md §3).
#
# Downloads the official EDB "binaries from installer" zip for Windows,
# verifies its MD5 against the pinned checksum, and extracts ONLY the files
# the embedded server needs:
#   - bin\ (without pgAdmin/wxWidgets/ecpg helpers),
#   - lib\ and share\ (server support files),
#   - the license files (server_license.txt + third-party notices) which must
#     ship with any redistribution (PostgreSQL License condition).
# Excluded: pgAdmin 4 (~780 MB GUI), StackBuilder, doc, include, wx*.dll.
#
# Prerequisites:
#   - Internet access.
#   - A destination OUTSIDE the repository and outside sync folders (OneDrive).
#
# Run from the repository root:
#   powershell -ExecutionPolicy Bypass -File scripts\fetch_postgresql_bundle.ps1 `
#     -Destination C:\ResearchOS_Spike_PG\bundle
#
# The bundle is resolved by the Tauri supervisor via ROS_POSTGRES_DIR (dev),
# TAURI_RESOURCE_DIR\postgresql (packaged) or <exe dir>\postgresql.

param(
    [Parameter(Mandatory = $true)]
    [string]$Destination,

    [string]$Version = "16.16-3",
    # Pinned MD5 of postgresql-<Version>-windows-x64-binaries.zip (EDB publishes
    # it next to the download). Bump together with $Version intentionally.
    [string]$ExpectedMd5 = "2d5094fe89031e287aaa96580e90209d",
    # Optional pre-downloaded archive (CI cache / offline rebuilds). The MD5 is
    # still verified, so the checksum gate cannot be bypassed.
    [string]$ZipPath
)

$ErrorActionPreference = "Stop"

$ZipName = "postgresql-$Version-windows-x64-binaries.zip"
$Url = "https://get.enterprisedb.com/postgresql/$ZipName"
$WorkDir = Join-Path $env:TEMP "ros_pg_bundle_$Version"
if (-not $ZipPath) {
    $ZipPath = Join-Path $WorkDir $ZipName
}
$OutRoot = Join-Path $Destination "postgresql"

if (Test-Path $OutRoot) {
    throw "Destination already contains a bundle: $OutRoot. Choose a new -Destination."
}

if (Test-Path $ZipPath) {
    Write-Host "Using pre-downloaded archive: $ZipPath"
} else {
    New-Item -ItemType Directory -Force -Path $WorkDir | Out-Null
    Write-Host "Downloading $Url ..."
    $ProgressPreference = "SilentlyContinue"
    Invoke-WebRequest -Uri $Url -OutFile $ZipPath
}

Write-Host "Verifying MD5 ..."
$actualMd5 = (Get-FileHash $ZipPath -Algorithm MD5).Hash.ToLower()
if ($actualMd5 -ne $ExpectedMd5.ToLower()) {
    throw "MD5 mismatch for $ZipName : expected $ExpectedMd5, got $actualMd5"
}

Write-Host "Extracting minimal server bundle to $OutRoot ..."
$ExpandDir = Join-Path $WorkDir "expand"
if (Test-Path $ExpandDir) {
    Remove-Item $ExpandDir -Recurse -Force
}
Expand-Archive -Path $ZipPath -DestinationPath $ExpandDir -Force
$SourceRoot = Join-Path $ExpandDir "pgsql"

New-Item -ItemType Directory -Force -Path (Join-Path $OutRoot "bin") | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $OutRoot "lib") | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $OutRoot "share") | Out-Null

# bin: everything except pgAdmin GUI helpers and embedded-PG client libraries
# the server does not need.
Get-ChildItem (Join-Path $SourceRoot "bin") -File |
    Where-Object { $_.Name -notmatch "^(wx|pgAdmin)|ecpg" } |
    Copy-Item -Destination (Join-Path $OutRoot "bin")
Copy-Item (Join-Path $SourceRoot "lib\*") -Destination (Join-Path $OutRoot "lib") -Recurse
Copy-Item (Join-Path $SourceRoot "share\*") -Destination (Join-Path $OutRoot "share") -Recurse

# License notices required by the PostgreSQL License and EDB packaging.
Copy-Item (Join-Path $SourceRoot "server_license.txt") -Destination $OutRoot
Copy-Item (Join-Path $SourceRoot "commandlinetools_3rd_party_licenses.txt") -Destination $OutRoot

# Provenance marker for the release manifest (SHA-256 recorded by CI/E2.4).
$sha256 = (Get-FileHash $ZipPath -Algorithm SHA256).Hash.ToLower()
Set-Content -Path (Join-Path $OutRoot "BUNDLE_VERSION.txt") -Value @"
version: $Version
source: $Url
md5: $actualMd5
sha256: $sha256
"@

Remove-Item $WorkDir -Recurse -Force

$sizeMb = [math]::Round((Get-ChildItem $OutRoot -Recurse -File | Measure-Object Length -Sum).Sum / 1MB, 0)
Write-Host ""
Write-Host "Bundle ready: $OutRoot (~$sizeMb MB)"
Write-Host "Point ROS_POSTGRES_DIR at it (or bundle under <exe dir>\postgresql)."