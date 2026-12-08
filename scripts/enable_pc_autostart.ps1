$startupDir = [Environment]::GetFolderPath("Startup")
$shortcutPath = Join-Path $startupDir "Kindle Desk Hub.lnk"
$wsh = New-Object -ComObject WScript.Shell
$shortcut = $wsh.CreateShortcut($shortcutPath)
$shortcut.TargetPath = "E:\Python312\pythonw.exe"
$shortcut.Arguments = "-m kindle_desk_hub.app"
$shortcut.WorkingDirectory = "E:\kindle-desk-hub"
$shortcut.WindowStyle = 7
$shortcut.Save()

$envCmd = "setx PYTHONPATH `"E:\kindle-desk-hub\src`""
cmd /c $envCmd | Out-Null

Write-Host "Kindle Desk Hub added to Windows Startup: $shortcutPath" -ForegroundColor Green
