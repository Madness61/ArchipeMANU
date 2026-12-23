# First run prepares a new installation and prints its public recipient key.
# A second run with -Archive imports a verified transfer into that installation.
param(
    [string]$Target = (Join-Path $env:USERPROFILE "ArchipeMANU-Host"),
    [string]$ApVersion = "0.6.8",
    [string]$Archive,
    [string]$Sha256,
    [switch]$Start,
    [switch]$LocalOnly,
    [switch]$NoCustomWorlds,
    [int]$Port = 8080
)
$ErrorActionPreference = "Stop"
$Target = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Target)
if ($Archive) { $Archive = (Resolve-Path -LiteralPath $Archive).ProviderPath }
$runtimeDir = Join-Path $Target "runtime"
$python = Join-Path $runtimeDir "venv\Scripts\python.exe"
Push-Location $PSScriptRoot
try {
    if ($Start) {
        if ($Archive) { throw "Import und Start bitte getrennt ausfuehren." }
        $dataDir = Join-Path $Target "restored\data"
        foreach ($file in "hub.db", "secret.key", "apworld_versions.sqlite3") {
            if (-not (Test-Path -LiteralPath (Join-Path $dataDir $file) -PathType Leaf)) {
                throw "Der wiederhergestellte Datenstand ist unvollstaendig."
            }
        }
        $env:AP_HOME = $runtimeDir
        $env:AP_SOURCE = Join-Path $runtimeDir "Archipelago"
        $env:AP_PYTHON = $python
        $env:HUB_DATA = $dataDir
        & .\start.ps1 -Port $Port -LocalOnly:$LocalOnly -NoCustomWorlds:$NoCustomWorlds
    } elseif (-not $Archive) {
        & py -3 -m hub.host_transfer prepare $Target
        if ($LASTEXITCODE) { throw "Ein neues, privates Zielverzeichnis ist erforderlich." }
        & .\setup.ps1 -ApHome $runtimeDir -ApVersion $ApVersion
        Write-Host "Diesen oeffentlichen Schluessel dem bisherigen Host geben:"
        & $python -m hub.host_transfer key $Target
        if ($LASTEXITCODE) { throw "Schluesselerstellung fehlgeschlagen." }
    } else {
        if (-not $Sha256) { $Sha256 = Read-Host "SHA-256 vom bisherigen Host" }
        $previousSource = $env:AP_SOURCE
        $env:AP_SOURCE = Join-Path $runtimeDir "Archipelago"
        try {
            & $python -m hub.host_transfer import $Target $Archive $Sha256
            if ($LASTEXITCODE) { throw "Wiederherstellung fehlgeschlagen." }
        } finally {
            $env:AP_SOURCE = $previousSource
        }
        Write-Host "AP-Einstellungen pruefen. Start: .\host-transfer.ps1 -Target `"$Target`" -Start -LocalOnly"
    }
} finally { Pop-Location }
