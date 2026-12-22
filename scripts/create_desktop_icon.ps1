# Puts a "Stock DB" icon on the desktop that starts the app and opens it in the browser (src/webapp/launch.py).
# Run it again after moving the repository or changing the Python it uses:
#   powershell -ExecutionPolicy Bypass -File scripts\create_desktop_icon.ps1
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$python = (& python -c "import sys; print(sys.executable)").Trim()
$path = Join-Path ([Environment]::GetFolderPath('Desktop')) 'Stock DB.lnk'
$link = (New-Object -ComObject WScript.Shell).CreateShortcut($path)
$link.TargetPath = $python
$link.Arguments = '-m src.webapp.launch'
$link.WorkingDirectory = $repo
$link.WindowStyle = 7  # minimised: closing the window stops the app
$link.IconLocation = "$env:SystemRoot\System32\imageres.dll,144"
$link.Description = 'Stock DB: start the app and open it in the browser'
$link.Save()
Write-Output "Created $path"
