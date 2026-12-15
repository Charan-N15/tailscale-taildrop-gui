# Builds the app into "dist\Taildrop GUI Sender\" (a folder with "Taildrop GUI Sender.exe" inside).
# A folder build opens much faster than a single-file exe, which has to unpack itself on every launch.
# Pass -OneFile to build the single-file "dist\Taildrop GUI Sender.exe" instead.
# Uses its own Python environment in .venv, made from requirements.txt on first run.
param([switch]$OneFile)
Set-Location $PSScriptRoot

$py = ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) {
    python -m venv .venv
}
& $py -m pip install --disable-pip-version-check -q -r requirements.txt
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }

$mode = if ($OneFile) { "--onefile" } else { "--onedir" }
# Excluded: modules the app never uses. QtNetwork and ssl/_hashlib would pull in OpenSSL (about 12 MB).
& $py -m PyInstaller --noconfirm --clean $mode --windowed `
    --name "Taildrop GUI Sender" `
    --exclude-module PySide6.QtNetwork `
    --exclude-module ssl `
    --exclude-module _ssl `
    --exclude-module _hashlib `
    --exclude-module numpy `
    --exclude-module unittest `
    --exclude-module pydoc `
    --workpath build --specpath build `
    taildrop_gui_sender.py
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }

if (-not $OneFile) {
    # Files Qt ships that this app never loads:
    #   opengl32sw.dll  software OpenGL fallback (about 20 MB); plain widgets don't use OpenGL
    #   translations    Qt's own strings in other languages; the app is English only
    #   tls, networkinformation   network plugins (no QtNetwork)
    $qt = "dist\Taildrop GUI Sender\_internal\PySide6"
    foreach ($p in "opengl32sw.dll", "translations", "plugins\tls", "plugins\networkinformation") {
        if (Test-Path "$qt\$p") { Remove-Item -Recurse -Force "$qt\$p" }
    }
    $mb = (Get-ChildItem "dist\Taildrop GUI Sender" -Recurse -File | Measure-Object Length -Sum).Sum / 1MB
    "Built dist\Taildrop GUI Sender ({0:N1} MB)" -f $mb
}
