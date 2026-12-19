#Requires -Version 5.1
<#
.SYNOPSIS
    MermerERP Windows Felaket Kurtarma / Sıfırdan Kurulum Scripti (kur.ps1)
.DESCRIPTION
    1. Python 3 kontrolü yapar ve proje kökünde .venv sanal ortamını oluşturur.
    2. requirements.txt paketlerini .venv içine kurar.
    3. .env dosyası yoksa .env.example dosyasından oluşturur.
    4. PostgreSQL tablolarını oluşturmak/doğrulamak için `flask --app app init-db` çalıştırır.
#>

$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ProjectRoot

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  MermerERP Windows Kurulum / Felaket Kurtarma (kur.ps1)" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan

# 1. Python 3 bul
$PythonCmd = $null
if (Get-Command py -ErrorAction SilentlyContinue) {
    $PythonCmd = "py"
    $PythonArgs = @("-3")
} elseif (Get-Command python -ErrorAction SilentlyContinue) {
    $PythonCmd = "python"
    $PythonArgs = @()
} else {
    Write-Error "Python 3 sistemde bulunamadi. Lutfen Python 3.11+ kurup PATH'e ekleyin."
    exit 1
}

# 2. .venv olustur
$VenvDir = Join-Path $ProjectRoot ".venv"
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
$VenvFlask = Join-Path $VenvDir "Scripts\flask.exe"

if (-not (Test-Path $VenvPython)) {
    Write-Host "[1/4] Sanal ortam (.venv) olusturuluyor..." -ForegroundColor Yellow
    & $PythonCmd @PythonArgs -m venv $VenvDir
    if ($LASTEXITCODE -ne 0) {
        Write-Error ".venv olusturulamadi."
        exit $LASTEXITCODE
    }
} else {
    Write-Host "[1/4] Mevcut .venv sanal ortami kullanilacak." -ForegroundColor Green
}

# 3. Bagimliliklari yukle
Write-Host "[2/4] requirements.txt bagimliliklari yukleniyor..." -ForegroundColor Yellow
& $VenvPython -m pip install --upgrade pip
if ($LASTEXITCODE -ne 0) {
    Write-Error "pip guncellenemedi."
    exit $LASTEXITCODE
}
& $VenvPython -m pip install -r (Join-Path $ProjectRoot "requirements.txt")
if ($LASTEXITCODE -ne 0) {
    Write-Error "requirements.txt paketleri yuklenemedi."
    exit $LASTEXITCODE
}

# 4. .env kontrol / kopyalama
$EnvFile = Join-Path $ProjectRoot ".env"
$EnvExample = Join-Path $ProjectRoot ".env.example"

if (-not (Test-Path $EnvFile)) {
    if (Test-Path $EnvExample) {
        Copy-Item $EnvExample $EnvFile
        Write-Host "[3/4] .env.example -> .env kopyalandi." -ForegroundColor Yellow
        Write-Host "      UYARI: Lutfen .env icindeki DATABASE_URL (PostgreSQL sifresi) ve FLASK_SECRET_KEY alanlarini duzenleyin!" -ForegroundColor Magenta
    } else {
        Write-Warning ".env.example bulunamadi; .env olusturulamadi."
    }
} else {
    Write-Host "[3/4] Mevcut .env dosyasi korundu." -ForegroundColor Green
}

# 5. Veritabani tablolarini olustur / dogrula
Write-Host "[4/4] Veritabani semasi hazirlaniyor (flask --app app init-db)..." -ForegroundColor Yellow
& $VenvFlask --app app init-db
if ($LASTEXITCODE -ne 0) {
    Write-Warning "init-db tamamlanamadi. PostgreSQL servisinin calistigindan ve .env icindeki DATABASE_URL bilgisinin dogru oldugundan emin olup komutu tekrar calistirin:"
    Write-Host "      .venv\Scripts\flask.exe --app app init-db" -ForegroundColor Cyan
    exit $LASTEXITCODE
}

Write-Host ""
Write-Host "Kurulum basariyla tamamlandi!" -ForegroundColor Green
Write-Host "Uygulamayi baslatmak icin:" -ForegroundColor Cyan
Write-Host "  .venv\Scripts\python.exe app.py" -ForegroundColor White
Write-Host "Gece otomatik yedekleme icin:" -ForegroundColor Cyan
Write-Host "  .venv\Scripts\python.exe scripts\auto_backup.py" -ForegroundColor White
