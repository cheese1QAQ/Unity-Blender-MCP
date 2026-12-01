<#
.SYNOPSIS
    Run Unity-Blender-MCP directly from source on Windows using uv + Python 3.12.
#>
param(
    [string]$Config = "config.toml",
    [switch]$Headless
)

$ErrorActionPreference = "Stop"
$HostDir = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Push-Location $HostDir
try {
    $UvExe = (Get-Command uv -ErrorAction SilentlyContinue)?.Source
    if (-not $UvExe) {
        $UvExe = Join-Path $env:USERPROFILE ".local\bin\uv.exe"
    }
    $ArgsList = @("run", "--python", "3.12", "unity-blender-mcp", "--config", $Config)
    if ($Headless) {
        $ArgsList += "--headless"
    }
    & $UvExe @ArgsList
}
finally {
    Pop-Location
}
