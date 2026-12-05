# JCufar: start monitoring automatically when you log in to Windows.
# Run it through install_autostart.bat.
#
# ASCII only and CRLF on purpose: Windows PowerShell 5.1 reads a script that has no BOM
# in the ANSI code page, so any non-ASCII character in this file could be misread.

$ErrorActionPreference = 'Stop'

$project  = $PSScriptRoot
$pythonw  = Join-Path $project '.venv\Scripts\pythonw.exe'
$mainPy   = Join-Path $project 'main.py'
$taskName = 'JCufar'

if (-not (Test-Path -LiteralPath $pythonw)) {
    Write-Host '[ERROR] .venv\Scripts\pythonw.exe was not found. Run install.bat first.'
    exit 1
}
if (-not (Test-Path -LiteralPath $mainPy)) {
    Write-Host '[ERROR] main.py was not found next to this script.'
    exit 1
}

# pythonw.exe has no console window; everything the program says goes to logs\jcufar.log
$arguments = '"' + $mainPy + '" run'
$userId = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name

$done = $false

# --- 1. Task Scheduler: starts at logon, restarts on failure, no 3-day execution limit ---
try {
    $action = New-ScheduledTaskAction -Execute $pythonw -Argument $arguments -WorkingDirectory $project
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $userId
    $settingsArgs = @{
        AllowStartIfOnBatteries    = $true
        DontStopIfGoingOnBatteries = $true
        StartWhenAvailable         = $true
        MultipleInstances          = 'IgnoreNew'
        ExecutionTimeLimit         = (New-TimeSpan -Seconds 0)
        RestartCount               = 3
        RestartInterval            = (New-TimeSpan -Minutes 1)
    }
    $settings = New-ScheduledTaskSettingsSet @settingsArgs
    $principal = New-ScheduledTaskPrincipal -UserId $userId -LogonType Interactive -RunLevel Limited
    $registerArgs = @{
        TaskName    = $taskName
        Action      = $action
        Trigger     = $trigger
        Settings    = $settings
        Principal   = $principal
        Description = 'JCufar: monitoring of new Kufar listings'
        Force       = $true
    }
    Register-ScheduledTask @registerArgs | Out-Null
    $done = $true
    Write-Host "[OK] Scheduled task '$taskName' created. JCufar will start when you log in."
}
catch {
    Write-Host ('[WARN] Task Scheduler refused the task: ' + $_.Exception.Message)
    Write-Host 'Trying the Startup folder instead ...'
}

# --- 2. Fallback: a shortcut in the Startup folder (needs no special rights) ---
if (-not $done) {
    try {
        $startupDir = [Environment]::GetFolderPath('Startup')
        $linkPath = Join-Path $startupDir 'JCufar.lnk'
        $shell = New-Object -ComObject WScript.Shell
        $shortcut = $shell.CreateShortcut($linkPath)
        $shortcut.TargetPath = $pythonw
        $shortcut.Arguments = $arguments
        $shortcut.WorkingDirectory = $project
        $shortcut.WindowStyle = 7
        $shortcut.Description = 'JCufar'
        $shortcut.Save()
        $done = $true
        Write-Host "[OK] Shortcut created in the Startup folder: $linkPath"
    }
    catch {
        Write-Host ('[ERROR] Could not set up autostart: ' + $_.Exception.Message)
        exit 1
    }
}

Write-Host ''
Write-Host 'It runs only while you are logged in to Windows, without a console window.'
Write-Host 'To start it right now without logging out: start.bat (or run: schtasks /Run /TN JCufar)'
Write-Host 'To see how it is doing: status.bat    To stop it: stop.bat    To remove autostart: uninstall_autostart.bat'
exit 0
