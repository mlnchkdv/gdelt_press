$ErrorActionPreference = 'Stop'

$repo = Split-Path -Parent $PSScriptRoot
$python = (Get-Command python.exe -CommandType Application | Select-Object -First 1).Source
$pythonWindowless = Join-Path (Split-Path -Parent $python) 'pythonw.exe'
if (-not (Test-Path -LiteralPath $pythonWindowless -PathType Leaf)) { throw "pythonw.exe is missing next to $python" }
$logDirectory = Join-Path $env:LOCALAPPDATA 'GDELT-history'
New-Item -ItemType Directory -Path $logDirectory -Force | Out-Null
$log = Join-Path $logDirectory 'gkg-fallback.log'
$script = Join-Path $repo 'gkg_fallback.py'
$utcNow = [datetime]::UtcNow
$triggers = foreach ($time in @('06:14:00', '16:08:00')) {
    $start = $utcNow.Date.Add([TimeSpan]::Parse($time, [Globalization.CultureInfo]::InvariantCulture))
    if ($start -le $utcNow) { $start = $start.AddDays(1) }
    New-ScheduledTaskTrigger -Daily -At $start.ToLocalTime()
}

$action = New-ScheduledTaskAction -Execute $pythonWindowless -Argument ('"{0}" --log "{1}"' -f $script, $log) -WorkingDirectory $repo
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -WakeToRun -MultipleInstances IgnoreNew `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 2)
$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$name = 'GDELT GKG fallback'
Register-ScheduledTask -TaskName $name -Action $action -Trigger $triggers -Settings $settings -Principal $principal `
    -Description 'Verify the latest GitHub GKG slot and dispatch the collector only when needed' -Force | Out-Null
Get-ScheduledTask -TaskName $name | Select-Object TaskName, State
Get-ScheduledTaskInfo -TaskName $name | Select-Object NextRunTime
