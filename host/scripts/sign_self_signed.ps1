<#
.SYNOPSIS
    Create a local self-signed Authenticode certificate (for personal/team Windows trust)
    and optionally export it as Base64 PFX for GitHub Actions Secrets (WIN_SIGN_PFX_BASE64).

.EXAMPLE
    # Generate a local self-signed cert and sign dist\Unity-Blender-MCP\Unity-Blender-MCP.exe
    .\scripts\sign_self_signed.ps1 -ExePath .\dist\Unity-Blender-MCP\Unity-Blender-MCP.exe -TrustCurrentUser
#>
param(
    [string]$Subject = "CN=cheese1QAQ Unity-Blender-MCP",
    [string]$ExePath = "",
    [switch]$TrustCurrentUser,
    [string]$ExportPfxPath = "",
    [string]$PfxPassword = ""
)

$ErrorActionPreference = "Stop"

$cert = Get-ChildItem Cert:\CurrentUser\My -CodeSigningCert | Where-Object { $_.Subject -eq $Subject } | Select-Object -First 1
if (-not $cert) {
    Write-Host "Creating self-signed Code Signing certificate: $Subject" -ForegroundColor Cyan
    $cert = New-SelfSignedCertificate `
        -Type CodeSigningCert `
        -Subject $Subject `
        -CertStoreLocation "Cert:\CurrentUser\My" `
        -NotAfter (Get-Date).AddYears(5)
}
Write-Host "Thumbprint: $($cert.Thumbprint)" -ForegroundColor Green

if ($TrustCurrentUser) {
    $tmpCer = Join-Path $env:TEMP "ubmcp_selfsign.cer"
    Export-Certificate -Cert $cert -FilePath $tmpCer -Force | Out-Null
    Import-Certificate -FilePath $tmpCer -CertStoreLocation "Cert:\CurrentUser\Root" | Out-Null
    Import-Certificate -FilePath $tmpCer -CertStoreLocation "Cert:\CurrentUser\TrustedPublisher" | Out-Null
    Remove-Item $tmpCer -Force
    Write-Host "Imported certificate into CurrentUser Root & TrustedPublisher stores." -ForegroundColor Green
}

if ($ExePath -ne "" -and (Test-Path $ExePath)) {
    $res = Set-AuthenticodeSignature -FilePath $ExePath -Certificate $cert -HashAlgorithm SHA256 -TimestampServer "http://timestamp.digicert.com"
    Write-Host "Sign status: $($res.Status) - $($res.StatusMessage)" -ForegroundColor Green
}

if ($ExportPfxPath -ne "") {
    if ($PfxPassword -eq "") { throw "Provide -PfxPassword when exporting PFX." }
    $sec = ConvertTo-SecureString -String $PfxPassword -Force -AsPlainText
    Export-PfxCertificate -Cert $cert -FilePath $ExportPfxPath -Password $sec | Out-Null
    $b64 = [Convert]::ToBase64String([IO.File]::ReadAllBytes($ExportPfxPath))
    Write-Host "Exported PFX to $ExportPfxPath" -ForegroundColor Green
    Write-Host "Base64 length: $($b64.Length) (set as GitHub Secret WIN_SIGN_PFX_BASE64)" -ForegroundColor Cyan
}
