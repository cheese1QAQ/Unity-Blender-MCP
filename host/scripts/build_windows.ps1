<#
.SYNOPSIS
    Build Unity-Blender-MCP Windows desktop executable (Dear ImGui + MCP Engine) via uv + Python 3.12 + PyInstaller.
    Embeds custom pixel-art app_icon.ico, PE version metadata, and optionally signs via Authenticode (signtool.exe).

.EXAMPLE
    .\scripts\build_windows.ps1
    .\scripts\build_windows.ps1 -OneFile
#>
param(
    [switch]$OneFile,
    [string]$VenvDir = "",
    [string]$SignPfxPath = "",
    [string]$SignPfxPassword = ""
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

    Write-Host "[1/5] Ensuring Python 3.12 toolchain via uv..." -ForegroundColor Cyan
    & $UvExe python install 3.12

    Write-Host "[2/5] Syncing project and dev dependencies (imgui-bundle, mcp, pillow, pyinstaller)..." -ForegroundColor Cyan
    & $UvExe sync --python 3.12 --group dev

    Write-Host "[3/5] Running PyInstaller build (with custom pixel icon & PE version info)..." -ForegroundColor Cyan
    $EntryScript = Join-Path $HostDir "src\unity_blender_mcp\launcher.py"
    $IconFile = Join-Path $HostDir "src\unity_blender_mcp\ui\assets\app_icon.ico"
    $VersionFile = Join-Path $HostDir "scripts\file_version_info.txt"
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

    if (Test-Path $IconFile) {
        $PyInstallerArgs += @("--icon", $IconFile)
    }
    if (Test-Path $VersionFile) {
        $PyInstallerArgs += @("--version-file", $VersionFile)
    }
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

    if ($OneFile) {
        $TargetExe = Join-Path $DistDir "Unity-Blender-MCP.exe"
        $ConfigDst = Join-Path $DistDir "config.example.toml"
    } else {
        $OutFolder = Join-Path $DistDir "Unity-Blender-MCP"
        $TargetExe = Join-Path $OutFolder "Unity-Blender-MCP.exe"
        $ConfigDst = Join-Path $OutFolder "config.example.toml"
    }

    Write-Host "[4/5] Copying config.example.toml alongside executable..." -ForegroundColor Cyan
    Copy-Item (Join-Path $HostDir "config.example.toml") $ConfigDst -Force

    # Optional Authenticode signing (local parameter or GitHub Actions WIN_SIGN_PFX_BASE64 secret)
    $TmpPfx = ""
    if ($SignPfxPath -eq "" -and $env:WIN_SIGN_PFX_BASE64) {
        $TmpPfx = Join-Path $env:TEMP "ubmcp_ci_sign.pfx"
        [IO.File]::WriteAllBytes($TmpPfx, [Convert]::FromBase64String($env:WIN_SIGN_PFX_BASE64))
        $SignPfxPath = $TmpPfx
        if ($SignPfxPassword -eq "" -and $env:WIN_SIGN_PFX_PASSWORD) {
            $SignPfxPassword = $env:WIN_SIGN_PFX_PASSWORD
        }
    }

    if ($SignPfxPath -ne "" -and (Test-Path $SignPfxPath)) {
        Write-Host "[5/5] Signing executable with Authenticode (SHA256 + RFC3161 timestamp)..." -ForegroundColor Cyan
        $SignTool = Get-Command signtool.exe -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source
        if (-not $SignTool) {
            $SignTool = Get-ChildItem "C:\Program Files (x86)\Windows Kits\10\bin\*\x64\signtool.exe" -ErrorAction SilentlyContinue |
                Sort-Object FullName -Descending | Select-Object -First 1 -ExpandProperty FullName
        }
        if (-not $SignTool) {
            throw "signtool.exe not found (install Windows SDK Signing Tools)."
        }
        & $SignTool sign /fd SHA256 /tr "http://timestamp.digicert.com" /td SHA256 /f $SignPfxPath /p $SignPfxPassword $TargetExe
        if ($LASTEXITCODE -ne 0) {
            throw "signtool.exe failed with exit code $LASTEXITCODE"
        }
        if ($TmpPfx -ne "" -and (Test-Path $TmpPfx)) { Remove-Item $TmpPfx -Force }
        Write-Host "Authenticode signature applied successfully!" -ForegroundColor Green
    } else {
        Write-Host "[5/5] No signing certificate configured (unsigned build; set WIN_SIGN_PFX_BASE64 or use scripts/sign_self_signed.ps1 to sign)." -ForegroundColor Yellow
    }

    Write-Host "Build complete: $TargetExe" -ForegroundColor Green
}
finally {
    Pop-Location
}
