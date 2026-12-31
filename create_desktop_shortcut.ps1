# Creates a Windows Desktop shortcut for MAIRA FlightTensioner with its WWII cockpit icon
$projectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$desktop = [Environment]::GetFolderPath("Desktop")
$lnkPath = Join-Path $desktop "MAIRA FlightTensioner.lnk"

$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($lnkPath)
$shortcut.TargetPath = Join-Path $projectDir "launch_flight_tensioner.bat"
$shortcut.WorkingDirectory = $projectDir
$shortcut.IconLocation = (Join-Path $projectDir "flight_tensioner\assets\flight_tensioner.ico") + ",0"
$shortcut.WindowStyle = 7  # Minimized
$shortcut.Description = "MAIRA FlightTensioner — DCS World Warbird G-Tensioner Controller"
$shortcut.Save()

Write-Output "Created Desktop shortcut: $lnkPath"
