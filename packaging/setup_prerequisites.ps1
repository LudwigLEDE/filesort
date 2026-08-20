<#
    KlarFold / doc-triage - prerequisite installer

    Installs everything the standalone app needs to run:
      * Ollama            (local AI engine)      -> winget: Ollama.Ollama
      * the AI model      (qwen2.5:7b, ~4.7 GB)  -> ollama pull
      * Tesseract OCR     (for scanned PDFs)     -> winget: UB-Mannheim.TesseractOCR

    Poppler is NOT required - the app has a built-in pypdfium2 fallback.

    Usage (from a normal PowerShell window):
        powershell -ExecutionPolicy Bypass -File .\packaging\setup_prerequisites.ps1

    Re-running is safe: anything already installed is skipped.
#>

$ErrorActionPreference = 'Stop'
$Model = 'qwen2.5:7b'

function Write-Step($msg) { Write-Host "`n==== $msg ====" -ForegroundColor Cyan }

# --- winget availability -------------------------------------------------
if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
    Write-Host "winget is not available on this PC." -ForegroundColor Red
    Write-Host "Install 'App Installer' from the Microsoft Store, then re-run this script."
    exit 1
}

function Install-IfMissing($displayName, $wingetId, $probeCmd) {
    Write-Step "Checking $displayName"
    if (Get-Command $probeCmd -ErrorAction SilentlyContinue) {
        Write-Host "$displayName already installed." -ForegroundColor Green
        return
    }
    Write-Host "Installing $displayName ($wingetId)..."
    winget install --exact --id $wingetId --accept-package-agreements --accept-source-agreements --silent
    Write-Host "$displayName install finished." -ForegroundColor Green
}

# --- Ollama --------------------------------------------------------------
Install-IfMissing 'Ollama' 'Ollama.Ollama' 'ollama'

# Locate ollama.exe even if PATH hasn't refreshed in this session.
$ollama = (Get-Command ollama -ErrorAction SilentlyContinue).Source
if (-not $ollama) { $ollama = Join-Path $env:LOCALAPPDATA 'Programs\Ollama\ollama.exe' }
if (-not (Test-Path $ollama)) {
    Write-Host "Could not find ollama.exe after install. Open a new terminal and re-run." -ForegroundColor Red
    exit 1
}

# --- Tesseract OCR -------------------------------------------------------
Install-IfMissing 'Tesseract OCR' 'UB-Mannheim.TesseractOCR' 'tesseract'
# Ensure the default install dir is on the user PATH (the app finds Tesseract via PATH).
$tessDir = 'C:\Program Files\Tesseract-OCR'
if (Test-Path (Join-Path $tessDir 'tesseract.exe')) {
    $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
    if (($userPath -split ';') -notcontains $tessDir) {
        [Environment]::SetEnvironmentVariable('Path', ($userPath.TrimEnd(';') + ';' + $tessDir), 'User')
        Write-Host "Added Tesseract to your PATH (takes effect in new windows)." -ForegroundColor Green
    }
}

# --- Make sure the Ollama service is up ----------------------------------
Write-Step "Starting Ollama"
$up = $false
try { Invoke-WebRequest -Uri 'http://localhost:11434/api/tags' -UseBasicParsing -TimeoutSec 3 | Out-Null; $up = $true } catch {}
if (-not $up) {
    Start-Process -FilePath $ollama -ArgumentList 'serve' -WindowStyle Hidden
    for ($i = 0; $i -lt 20 -and -not $up; $i++) {
        Start-Sleep -Seconds 1
        try { Invoke-WebRequest -Uri 'http://localhost:11434/api/tags' -UseBasicParsing -TimeoutSec 3 | Out-Null; $up = $true } catch {}
    }
}
if ($up) { Write-Host "Ollama is running." -ForegroundColor Green }
else { Write-Host "Ollama did not respond yet; the model pull may still work once it starts." -ForegroundColor Yellow }

# --- Pull the model ------------------------------------------------------
Write-Step "Downloading AI model '$Model' (this is the big ~4.7 GB download)"
$have = & $ollama list 2>$null | Select-String -SimpleMatch $Model
if ($have) {
    Write-Host "Model '$Model' already present." -ForegroundColor Green
} else {
    & $ollama pull $Model
    Write-Host "Model '$Model' downloaded." -ForegroundColor Green
}

Write-Step "Done"
Write-Host "All prerequisites are ready. You can now launch DocTriage.exe." -ForegroundColor Green
