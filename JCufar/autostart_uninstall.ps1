# JCufar: remove the autostart (scheduled task and/or Startup-folder shortcut).
# Run it through uninstall_autostart.bat. ASCII only and CRLF on purpose (see autostart_install.ps1).

$ErrorActionPreference = 'Stop'

$taskName = 'JCufar'
$removed = $false

try {
    $task = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    if ($task) {
        Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
        $removed = $true
        Write-Host "[OK] Scheduled task '$taskName' removed."
    }
}
catch {
    Write-Host ('[WARN] Could not remove the scheduled task: ' + $_.Exception.Message)
}

try {
    $linkPath = Join-Path ([Environment]::GetFolderPath('Startup')) 'JCufar.lnk'
    if (Test-Path -LiteralPath $linkPath) {
        Remove-Item -LiteralPath $linkPath -Force
        $removed = $true
        Write-Host "[OK] Startup shortcut removed: $linkPath"
    }
}
catch {
    Write-Host ('[WARN] Could not remove the Startup shortcut: ' + $_.Exception.Message)
}

if (-not $removed) {
    Write-Host 'Autostart was not configured - nothing to remove.'
}
Write-Host 'If JCufar is running right now, stop it with stop.bat.'
exit 0
