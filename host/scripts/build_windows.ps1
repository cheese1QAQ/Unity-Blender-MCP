<#
.SYNOPSIS
    Build Unity-Blender-MCP Windows desktop executable (Dear ImGui + MCP Engine) via uv + Python 3.12 + PyInstaller.

.EXAMPLE
    .\scripts\build_windows.ps1
    .\scripts\build_windows.ps1 -OneFile
#>
param(
    [switch]$OneFile,
    [string]$VenvDir = ""
)

$ErrorActionPreference = "Stop"

$HostDir = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Push-Location $HostDir
try {
    $UvCmd = Get-Command uv -ErrorAction SilentlyContinue
    if (-not $UvCmd) {
        $Candidate = Join-Path $env:USERPROFILE ".local\bin\uv.exe"
        if (Test-Path $Candidate) {
            $UvExe = $Candidate
        } else {
            throw "uv not found. Install uv first: irm https://astral.sh/uv/install.ps1 | iex"
        }
    } else {
        $UvExe = $UvCmd.Source
    }

    if ($VenvDir -ne "") {
        $env:UV_PROJECT_ENVIRONMENT = $VenvDir
    }

    Write-Host "[1/4] Ensuring Python 3.12 toolchain via uv..." -ForegroundColor Cyan
    & $UvExe python install 3.12

    Write-Host "[2/4] Syncing project and dev dependencies (imgui-bundle, mcp, pillow, pyinstaller)..." -ForegroundColor Cyan
    & $UvExe sync --python 3.12 --group dev

    Write-Host "[3/4] Running PyInstaller build..." -ForegroundColor Cyan
    $EntryScript = Join-Path $HostDir "src\unity_blender_mcp\launcher.py"
    $DistDir = Join-Path $HostDir "dist"
    $BuildDir = Join-Path $HostDir "build"

    $PyInstallerArgs = @(
        "run", "--python", "3.12", "pyinstaller",
        "--noconfirm",
        "--clean",
        "--name", "Unity-Blender-MCP",
        "--windowed",
        "--collect-data", "unity_blender_mcp",
        "--collect-data", "imgui_bundle",
        "--collect-binaries", "imgui_bundle",
        "--hidden-import", "imgui_bundle",
        "--collect-submodules", "mcp.server",
        "--collect-submodules", "mcp.shared",
        "--collect-data", "mcp",
        "--exclude-module", "mcp.cli",
        "--hidden-import", "uvicorn.logging",
        "--hidden-import", "uvicorn.loops.auto",
        "--hidden-import", "uvicorn.protocols.http.auto",
        "--hidden-import", "uvicorn.protocols.websockets.auto",
        "--hidden-import", "uvicorn.lifespan.on",
        "--distpath", $DistDir,
        "--workpath", $BuildDir
    )

    if ($OneFile) {
        $PyInstallerArgs += "--onefile"
    } else {
        $PyInstallerArgs += "--onedir"
    }
    $PyInstallerArgs += $EntryScript

    & $UvExe @PyInstallerArgs
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller failed with exit code $LASTEXITCODE"
    }

    Write-Host "[4/4] Copying config.example.toml alongside executable..." -ForegroundColor Cyan
    if ($OneFile) {
        Copy-Item (Join-Path $HostDir "config.example.toml") (Join-Path $DistDir "config.example.toml") -Force
        Write-Host "Build complete: $(Join-Path $DistDir 'Unity-Blender-MCP.exe')" -ForegroundColor Green
    } else {
        $OutFolder = Join-Path $DistDir "Unity-Blender-MCP"
        Copy-Item (Join-Path $HostDir "config.example.toml") (Join-Path $OutFolder "config.example.toml") -Force
        Write-Host "Build complete: $(Join-Path $OutFolder 'Unity-Blender-MCP.exe')" -ForegroundColor Green
    }
}
finally {
    Pop-Location
}
