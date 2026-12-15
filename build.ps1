# Builds the Windows app, zip and Setup.exe into dist\. The build itself is build.py (the same on every system).
Set-Location $PSScriptRoot
python build.py @args
exit $LASTEXITCODE
