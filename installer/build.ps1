# Builds FlowFrame.exe (PyInstaller) and then the installer FlowFrame-Setup-<version>.exe (Inno Setup).
# Usage:  powershell -ExecutionPolicy Bypass -File installer\build.ps1
# Needs:  Python with pyinstaller, pystray, pillow;  Inno Setup 6 (winget install JRSoftware.InnoSetup)
$ErrorActionPreference = 'Stop'
$here = $PSScriptRoot
$root = Split-Path $here
$build = Join-Path $here 'build'
New-Item -ItemType Directory -Force $build | Out-Null

# 1) the app as FlowFrame.exe (+ _internal folder)
Copy-Item "$root\flowframe.pyw" "$build\FlowFrame.py" -Force
python -m PyInstaller --noconfirm --clean --windowed --onedir --name FlowFrame `
    --icon "$root\flowframe.ico" --hidden-import pystray._win32 `
    --exclude-module numpy --exclude-module cv2 `
    --distpath "$build\dist" --workpath "$build\work" --specpath $build "$build\FlowFrame.py"
if ($LASTEXITCODE) { throw "PyInstaller failed" }

# 2) the installer
$iscc = @("$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe", "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
          "$env:ProgramFiles\Inno Setup 6\ISCC.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) { throw "Inno Setup 6 not found: winget install JRSoftware.InnoSetup" }
& $iscc "$here\FlowFrame.iss"
if ($LASTEXITCODE) { throw "Inno Setup failed" }
Get-ChildItem "$here\Output\*.exe" | Select-Object Name, @{n='MB'; e={[math]::Round($_.Length / 1MB)}}
