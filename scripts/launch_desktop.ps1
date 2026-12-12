param(
    [ValidateSet("dev", "release")]
    [string]$Mode = "dev"
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$DesktopDir = Join-Path $RepoRoot "apps\desktop"
$CargoBin = Join-Path $env:USERPROFILE ".cargo\bin"

if ((Test-Path $CargoBin) -and -not ($env:PATH -like "*$CargoBin*")) {
    $env:PATH = "$CargoBin;$env:PATH"
}

Push-Location $DesktopDir
try {
    if ($Mode -eq "release") {
        pnpm run build
        & cargo build --release --manifest-path (Join-Path $DesktopDir "src-tauri\Cargo.toml")
        $Exe = Join-Path $DesktopDir "src-tauri\target\release\manusift-desktop.exe"
        Write-Host "[ManuSift] Launching standalone desktop executable: $Exe"
        & $Exe
    } else {
        Write-Host "[ManuSift] Launching Tauri v2 desktop dev mode..."
        pnpm run tauri:dev
    }
} finally {
    Pop-Location
}
