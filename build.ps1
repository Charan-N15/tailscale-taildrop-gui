# Builds the app into "dist\Taildrop GUI Sender\" (a folder with "Taildrop GUI Sender.exe" inside).
# A folder build opens much faster than a single-file exe, which has to unpack itself on every launch.
# Pass -OneFile to build the single-file "dist\Taildrop GUI Sender.exe" instead.
# Needs: python -m pip install pillow tkinterdnd2 pystray pyinstaller
param([switch]$OneFile)
Set-Location $PSScriptRoot
$mode = if ($OneFile) { "--onefile" } else { "--onedir" }
# Excluded: libraries the app never uses but Pillow pulls in (numpy alone is 35 MB).
python -m PyInstaller --noconfirm --clean $mode --windowed `
    --name "Taildrop GUI Sender" `
    --collect-all tkinterdnd2 `
    --hidden-import pystray._win32 `
    --exclude-module numpy `
    --exclude-module PIL._avif `
    --exclude-module PIL._imagingft `
    --exclude-module PIL.ImageFont `
    --exclude-module ssl `
    --exclude-module _ssl `
    --exclude-module unittest `
    --exclude-module pydoc `
    --workpath build --specpath build `
    taildrop_gui_sender.py
