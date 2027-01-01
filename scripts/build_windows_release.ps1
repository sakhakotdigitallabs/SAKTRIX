param(
    [switch]$Sign,
    [switch]$PrepareForSignPath,
    [string]$CertificateThumbprint,
    [string]$TimestampUrl = "https://timestamp.digicert.com",
    [string]$OutputDirectory
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

if ($Sign -and $PrepareForSignPath) {
    throw "-Sign and -PrepareForSignPath are mutually exclusive."
}
if (-not $Sign -and -not $PrepareForSignPath) {
    throw "Unsigned MSI builds are disabled. Supply -Sign and an authorized code-signing certificate."
}
if ($PrepareForSignPath -and [string]::IsNullOrWhiteSpace($OutputDirectory)) {
    throw "-OutputDirectory is required with -PrepareForSignPath."
}
if ($Sign) {
    if ([string]::IsNullOrWhiteSpace($CertificateThumbprint)) {
        throw "-CertificateThumbprint is required when -Sign is specified."
    }
    $CertificateThumbprint = ($CertificateThumbprint -replace '\s', '').ToUpperInvariant()
    if ($CertificateThumbprint -notmatch '^[0-9A-F]{40}$') {
        throw "Certificate thumbprint must be a 40-character SHA-1 certificate thumbprint."
    }
    $SignToolPath = (Get-Command signtool.exe -ErrorAction SilentlyContinue).Source
    if ([string]::IsNullOrWhiteSpace($SignToolPath)) {
        $SdkBin = Join-Path ([Environment]::GetFolderPath("ProgramFilesX86")) `
            "Windows Kits\10\bin"
        if (Test-Path $SdkBin) {
            $SdkSignTools = @(
                Get-ChildItem -Path $SdkBin -Filter signtool.exe -File -Recurse `
                    -ErrorAction SilentlyContinue |
                    Where-Object { $_.Directory.Name -eq "x64" } |
                    Sort-Object { [version]$_.Directory.Parent.Name } -Descending
            )
            if ($SdkSignTools.Count -gt 0) {
                $SignToolPath = $SdkSignTools[0].FullName
            }
        }
    }
    if ([string]::IsNullOrWhiteSpace($SignToolPath)) {
        throw "Windows SDK x64 signtool.exe is required for signing."
    }
    $SigningCertificate = Get-ChildItem Cert:\CurrentUser\My -ErrorAction SilentlyContinue |
        Where-Object { $_.Thumbprint -eq $CertificateThumbprint } |
        Select-Object -First 1
    if ($null -eq $SigningCertificate) {
        throw "The specified signing certificate is not installed in the current user's certificate store."
    }
    if (-not $SigningCertificate.HasPrivateKey) {
        throw "The signing certificate has no accessible private key."
    }
    $CurrentTime = Get-Date
    if ($SigningCertificate.NotBefore -gt $CurrentTime -or $SigningCertificate.NotAfter -le $CurrentTime) {
        throw "The signing certificate is not currently valid."
    }
    $SigningEkus = @(
        $SigningCertificate.EnhancedKeyUsageList |
            ForEach-Object { $_.ObjectId.Value }
    )
    if ($SigningEkus -notcontains "1.3.6.1.5.5.7.3.3") {
        throw "The certificate is not valid for code signing."
    }
}

$Python = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) {
    $Python = (Get-Command python -ErrorAction Stop).Source
}
$LockFile = Join-Path $Root "requirements-win-py311.lock"
if (-not (Test-Path $LockFile)) {
    throw "Reviewed requirements-win-py311.lock is required before a release build."
}
$PythonTarget = & $Python -c "import struct,sys; print(str(sys.version_info.major)+'.'+str(sys.version_info.minor)+':'+str(struct.calcsize('P')*8))"
if ($LASTEXITCODE -ne 0 -or $PythonTarget -ne "3.11:64") {
    throw "Release builds require the reviewed 64-bit Python 3.11 environment; found '$PythonTarget'."
}
& $Python -m pip check
if ($LASTEXITCODE -ne 0) {
    throw "pip check failed; the release environment is inconsistent."
}
$PyInstaller = Join-Path (Split-Path -Parent $Python) "pyinstaller.exe"
$PipAudit = Join-Path (Split-Path -Parent $Python) "pip-audit.exe"
$Wix = Get-Command wix -ErrorAction SilentlyContinue
if (-not (Test-Path $PyInstaller)) {
    throw "PyInstaller is missing from the selected Python environment."
}
if (-not (Test-Path $PipAudit)) {
    throw "pip-audit is missing from the selected Python environment."
}
if ($null -eq $Wix) {
    throw "WiX Toolset v4+ CLI 'wix' is required; no MSI was created."
}

$VersionMatch = Select-String -Path (Join-Path $Root "pyproject.toml") `
    -Pattern '^\s*version\s*=\s*"([^"]+)"' |
    Select-Object -First 1
if ($null -eq $VersionMatch -or $VersionMatch.Matches.Count -eq 0) {
    throw "Could not read the application version from pyproject.toml."
}
$Version = $VersionMatch.Matches[0].Groups[1].Value
$DedicatedOutput = -not [string]::IsNullOrWhiteSpace($OutputDirectory)
if ($DedicatedOutput) {
    if (-not [System.IO.Path]::IsPathRooted($OutputDirectory)) {
        $OutputDirectory = Join-Path $Root $OutputDirectory
    }
    $Dist = [System.IO.Path]::GetFullPath($OutputDirectory)
    if (Test-Path $Dist) {
        $ExistingOutput = Get-ChildItem -LiteralPath $Dist -Force | Select-Object -First 1
        if ($null -ne $ExistingOutput) {
            throw "Dedicated output directory must be new or empty: $Dist"
        }
    }
    else {
        New-Item -ItemType Directory -Path $Dist | Out-Null
    }
}
else {
    $Dist = Join-Path $Root "dist"
}
$ArtifactPrefix = if ($PrepareForSignPath) { "UNSIGNED-PRE-RELEASE-" } else { "" }
$Msi = Join-Path $Dist ($ArtifactPrefix + "SAKTRIX-$Version-x64-per-user.msi")
$Sbom = Join-Path $Dist ($ArtifactPrefix + "SAKTRIX-$Version-dependencies.cdx.json")
$Manifest = Join-Path $Dist ($ArtifactPrefix + "SAKTRIX-$Version-release-manifest.json")
$Work = Join-Path ([System.IO.Path]::GetTempPath()) "saktrix-pyinstaller-$([guid]::NewGuid().ToString('N'))"
$WixWork = Join-Path ([System.IO.Path]::GetTempPath()) "saktrix-wix-$([guid]::NewGuid().ToString('N'))"
$WixPdb = Join-Path $WixWork "SAKTRIX.wixpdb"
New-Item -ItemType Directory -Path $Work | Out-Null

& $Python -m PyInstaller --noconfirm --clean --windowed --name SAKTRIX `
    --distpath $Dist --workpath $Work --specpath $Work --paths (Join-Path $Root "src") `
    (Join-Path $Root "scripts\launch_saktrix.py")
if ($LASTEXITCODE -ne 0) {
    if (Test-Path $Work) {
        Remove-Item -LiteralPath $Work -Recurse -Force
    }
    throw "PyInstaller failed with exit code $LASTEXITCODE."
}
if (Test-Path $Work) {
    Remove-Item -LiteralPath $Work -Recurse -Force
}

$ApplicationExecutable = Join-Path $Dist "SAKTRIX\SAKTRIX.exe"
if (-not (Test-Path -Path $ApplicationExecutable -PathType Leaf)) {
    throw "PyInstaller did not produce the expected SAKTRIX.exe."
}
if ($Sign) {
    & $SignToolPath sign /sha1 $CertificateThumbprint /fd SHA256 `
        /tr $TimestampUrl /td SHA256 $ApplicationExecutable
    if ($LASTEXITCODE -ne 0) {
        throw "Application executable signing failed with exit code $LASTEXITCODE."
    }
    & $SignToolPath verify /pa /v $ApplicationExecutable
    if ($LASTEXITCODE -ne 0) {
        throw "Signed application executable verification failed with exit code $LASTEXITCODE."
    }
}

$GeneratedWxs = Join-Path $WixWork "ApplicationFiles.generated.wxs"
New-Item -ItemType Directory -Path $WixWork | Out-Null
try {
    & $Python (Join-Path $Root "scripts\generate_wix_payload.py") `
        --source (Join-Path $Dist "SAKTRIX") --output $GeneratedWxs
    if ($LASTEXITCODE -ne 0) {
        throw "WiX payload generation failed with exit code $LASTEXITCODE."
    }

    & $Wix.Source build (Join-Path $Root "installer\Package.wxs") $GeneratedWxs `
        -arch x64 -d "AppVersion=$Version" -pdb $WixPdb -o $Msi
    if ($LASTEXITCODE -ne 0) {
        throw "WiX failed with exit code $LASTEXITCODE."
    }

    & $Wix.Source msi validate $Msi -pdb $WixPdb
    if ($LASTEXITCODE -ne 0) {
        throw "Standard MSI ICE validation failed with exit code $LASTEXITCODE."
    }
}
finally {
    if (Test-Path $WixWork) {
        Remove-Item -LiteralPath $WixWork -Recurse -Force
    }
}

& $PipAudit --format cyclonedx-json --output $Sbom
if ($LASTEXITCODE -ne 0) {
    throw "Dependency audit/SBOM generation failed with exit code $LASTEXITCODE."
}

if ($Sign) {
    & $SignToolPath sign /sha1 $CertificateThumbprint /fd SHA256 `
        /tr $TimestampUrl /td SHA256 $Msi
    if ($LASTEXITCODE -ne 0) {
        throw "MSI signing failed with exit code $LASTEXITCODE."
    }
    & $SignToolPath verify /pa /v $Msi
    if ($LASTEXITCODE -ne 0) {
        throw "Signed MSI verification failed with exit code $LASTEXITCODE."
    }
}

$MsiHash = (Get-FileHash -Path $Msi -Algorithm SHA256).Hash.ToLowerInvariant()
$SbomHash = (Get-FileHash -Path $Sbom -Algorithm SHA256).Hash.ToLowerInvariant()
$ApplicationExecutableHash = (
    Get-FileHash -Path $ApplicationExecutable -Algorithm SHA256
).Hash.ToLowerInvariant()
Set-Content -Path "$Msi.sha256" -Value "$MsiHash *$(Split-Path -Leaf $Msi)" -Encoding ascii
Set-Content -Path "$Sbom.sha256" -Value "$SbomHash *$(Split-Path -Leaf $Sbom)" -Encoding ascii
$ReleaseManifest = [ordered]@{
    product = "SAKTRIX"
    version = $Version
    architecture = "x64"
    installer_scope = "per-user"
    application_executable = [ordered]@{
        file = "SAKTRIX/SAKTRIX.exe"
        sha256 = $ApplicationExecutableHash
        signed = [bool]$Sign
    }
    installer = [ordered]@{
        file = (Split-Path -Leaf $Msi)
        sha256 = $MsiHash
        signed = [bool]$Sign
    }
    sbom = [ordered]@{
        file = (Split-Path -Leaf $Sbom)
        format = "CycloneDX JSON"
        sha256 = $SbomHash
    }
    created_utc = [DateTime]::UtcNow.ToString("o")
}
$ManifestJson = $ReleaseManifest | ConvertTo-Json -Depth 5
Set-Content -Path $Manifest -Value $ManifestJson -Encoding utf8
$ManifestHash = (Get-FileHash -Path $Manifest -Algorithm SHA256).Hash.ToLowerInvariant()
Set-Content -Path "$Manifest.sha256" `
    -Value "$ManifestHash *$(Split-Path -Leaf $Manifest)" -Encoding ascii
Write-Output "MSI: $Msi"
Write-Output "SBOM: $Sbom"
Write-Output "Release manifest: $Manifest"
Write-Output "MSI SHA-256: $MsiHash"
Write-Output "SBOM SHA-256: $SbomHash"
Write-Output "Application executable SHA-256: $ApplicationExecutableHash"
Write-Output "Signed: $([bool]$Sign)"
if ($PrepareForSignPath) {
    Write-Output "Status: UNSIGNED PRE-RELEASE; not for production installation."
}
