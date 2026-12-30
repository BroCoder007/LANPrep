param([string] $Python = ".\.venv\Scripts\python.exe")
$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot
New-Item -Force -ItemType Directory build | Out-Null
$bundle = "build\nsis-bundle-3.13.tar.gz"
if (!(Test-Path $bundle)) {
    Invoke-WebRequest -Uri "https://github.com/electron-userland/electron-builder-binaries/releases/download/nsis%402.0.4/nsis-bundle-3.13.tar.gz" -OutFile $bundle
}
if ((Get-FileHash $bundle).Hash -ne "c18e9ad9684cf4c5bbd7b768cbf1b056d40771d7bd9ae1b513346452decf89d2") {
    throw "NSIS package hash mismatch"
}
tar -xzf $bundle -C build
if ($LASTEXITCODE) {throw "Cannot extract NSIS"}
& $Python -m PyInstaller --noconfirm --onedir --windowed --name LANPrep --icon packaging/lanprep.ico --collect-all zeroconf --add-data "ui:ui" --add-data "examples:examples" --exclude-module pytest --exclude-module playwright --log-level WARN app.py
if ($LASTEXITCODE) {throw "PyInstaller failed"}
& $Python packaging/prepare.py
if ($LASTEXITCODE) {throw "Package preparation failed"}
& .\build\nsis-bundle\makensis.cmd /V2 packaging\installer.nsi
if ($LASTEXITCODE) {throw "Installer build failed"}
$files = @("LANPrep-Setup.exe", "LANPrep-Portable.zip")
$files | ForEach-Object { (Get-FileHash "dist\$_").Hash.ToLowerInvariant() + "  $_" } | Set-Content -Encoding ascii dist\SHA256SUMS.txt
Get-Content dist\SHA256SUMS.txt
