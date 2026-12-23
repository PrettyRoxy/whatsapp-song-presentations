<#
.SYNOPSIS
Manage this project's worker or WhatsApp listener with Windows Task Scheduler.
.DESCRIPTION
Installs a current-user logon task, not a boot-time service. No administrator
rights or stored Windows password are required under normal local policy.
Both components run without a console using this project's virtual environment.
The computer must be awake and the user signed in; signing out stops the task.
Shutdown or stopping the task during publication may require reviewing Google
Slides and the job status before retrying, to avoid duplicate presentations.

Worker Install requires credentials.json and token.json. Complete the application's
manual Google sign-in first if token.json is missing. Secrets are never printed.
WhatsApp Install requires the Node dependencies, listener configuration, and an
already paired linked session. Complete pairing/configuration first; this task
does not pair interactively and does not require Google credentials or tokens.
Worker output is in runtime\worker.log; WhatsApp output is in
runtime\whatsapp\listener.log. Status also shows scheduler results.
.EXAMPLE
.\app\background_processing\windows_runner.ps1 -Action Install
.EXAMPLE
.\app\background_processing\windows_runner.ps1 -Action Status
.EXAMPLE
.\app\background_processing\windows_runner.ps1 -Action Start -TaskName SongPresentationWorker
.EXAMPLE
.\app\background_processing\windows_runner.ps1 -Action Stop
.EXAMPLE
.\app\background_processing\windows_runner.ps1 -Action Uninstall
.EXAMPLE
.\app\background_processing\windows_runner.ps1 -Component WhatsApp -Action Install
.EXAMPLE
.\app\background_processing\windows_runner.ps1 -Component WhatsApp -Action Status
.EXAMPLE
.\app\background_processing\windows_runner.ps1 -Component WhatsApp -Action Start
.EXAMPLE
.\app\background_processing\windows_runner.ps1 -Component WhatsApp -Action Stop
.EXAMPLE
.\app\background_processing\windows_runner.ps1 -Component WhatsApp -Action Uninstall
.NOTES
Install registers and immediately starts the task. Reinstall updates only a task
whose action already matches this project. Uninstall stops and removes the task;
it does not delete job data, credentials, linked sessions, or logs. Component
defaults to Worker. Default task names are SongPresentationWorker and
SongPresentationWhatsApp; TaskName overrides the selected component's root-folder
task name. A task belonging to the other component will not be changed.
Local Windows policy can still deny ScheduledTasks access.
#>
[CmdletBinding()]
param(
    [ValidateSet('Install', 'Start', 'Stop', 'Status', 'Uninstall')]
    [string]$Action = 'Status',

    [ValidateNotNullOrEmpty()]
    [string]$TaskName = 'SongPresentationWorker',

    [ValidateSet('Worker', 'WhatsApp')]
    [string]$Component = 'Worker'
)

Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'

if (-not $PSBoundParameters.ContainsKey('TaskName')) {
    $TaskName = if ($Component -eq 'WhatsApp') { 'SongPresentationWhatsApp' } else { 'SongPresentationWorker' }
}

$projectRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..'))
$pythonPath = Join-Path $projectRoot '.venv\Scripts\pythonw.exe'
$workerPath = if ($Component -eq 'WhatsApp') {
    Join-Path $projectRoot 'app\whatsapp_group\whatsapp_runner.py'
} else {
    Join-Path $projectRoot 'app\background_processing\unattended.py'
}
$workerModule = if ($Component -eq 'WhatsApp') {
    'app.whatsapp_group.whatsapp_runner'
} else {
    'app.background_processing.unattended'
}
$workerLog = if ($Component -eq 'WhatsApp') {
    Join-Path $projectRoot 'runtime\whatsapp\listener.log'
} else {
    Join-Path $projectRoot 'runtime\worker.log'
}
$taskDescription = if ($Component -eq 'WhatsApp') {
    'WhatsApp song request listener; requires this user signed in and the computer awake.'
} else {
    'Sequential song presentation worker; requires this user signed in and the computer awake.'
}
$workerArguments = '-m {0} run' -f $workerModule
$taskPath = '\'

function Get-ProjectTask {
    # Enumerating avoids wildcard interpretation of TaskName and distinguishes
    # a missing task from an access or scheduler-service failure.
    $matches = @(Get-ScheduledTask -TaskPath $taskPath -ErrorAction Stop |
        Where-Object { $_.TaskName -eq $TaskName })
    if ($matches.Count -gt 1) {
        throw "More than one matching task was returned for '$TaskName'."
    }
    if ($matches.Count -eq 1) {
        return $matches[0]
    }
    return $null
}

function Assert-ProjectTask {
    param([Parameter(Mandatory = $true)]$Task)

    $actions = @($Task.Actions)
    if ($actions.Count -ne 1 -or
        $actions[0].Execute -ne $pythonPath -or
        $actions[0].Arguments -ne $workerArguments -or
        $actions[0].WorkingDirectory -ne $projectRoot) {
        throw "Task '$TaskName' does not match this project's $Component action. Refusing to change it; choose a different -TaskName."
    }
}

function Show-ProjectTask {
    $task = Get-ProjectTask
    if ($null -eq $task) {
        Write-Output "Task '$TaskName' is not installed."
        return
    }
    $info = Get-ScheduledTaskInfo -TaskName $TaskName -TaskPath $taskPath -ErrorAction Stop
    [pscustomobject]@{
        TaskName = $task.TaskName
        State = $task.State
        MatchesProject = (@($task.Actions).Count -eq 1 -and
            $task.Actions[0].Execute -eq $pythonPath -and
            $task.Actions[0].Arguments -eq $workerArguments -and
            $task.Actions[0].WorkingDirectory -eq $projectRoot)
        LastRunTime = $info.LastRunTime
        LastTaskResult = $info.LastTaskResult
        NextRunTime = $info.NextRunTime
        WorkerLog = $workerLog
    } | Format-List
}

try {
    if ([string]::IsNullOrWhiteSpace($TaskName) -or $TaskName -match '[\\/]') {
        throw 'TaskName must be a nonempty name without path separators.'
    }
    if ($env:OS -ne 'Windows_NT') {
        throw 'This script requires Windows and the ScheduledTasks PowerShell module.'
    }
    Import-Module ScheduledTasks -ErrorAction Stop

    if ($Action -eq 'Status') {
        Show-ProjectTask
        exit 0
    }

    $existing = Get-ProjectTask
    if ($null -ne $existing) {
        Assert-ProjectTask -Task $existing
    }

    switch ($Action) {
        'Install' {
            $requiredFiles = @($pythonPath, $workerPath)
            if ($Component -eq 'WhatsApp') {
                $requiredFiles += @(
                    (Join-Path $projectRoot 'app\whatsapp_group\whatsapp_listener.cjs'),
                    (Join-Path $projectRoot 'node_modules\whatsapp-web.js\package.json'),
                    (Join-Path $projectRoot 'runtime\whatsapp\config.json')
                )
            } else {
                $requiredFiles += @(
                    (Join-Path $projectRoot 'app\presentation_creation\pipeline.py'),
                    (Join-Path $projectRoot 'credentials.json')
                )
            }
            foreach ($requiredPath in $requiredFiles) {
                if (-not (Test-Path -LiteralPath $requiredPath -PathType Leaf)) {
                    if ($Component -eq 'WhatsApp') {
                        throw "Required WhatsApp file is missing: $requiredPath. Install the listener dependencies and complete pairing/configuration before installing the task."
                    }
                    throw "Required file is missing: $requiredPath"
                }
            }
            if ($Component -eq 'WhatsApp') {
                $configPath = Join-Path $projectRoot 'runtime\whatsapp\config.json'
                try {
                    $config = Get-Content -LiteralPath $configPath -Raw | ConvertFrom-Json
                } catch {
                    throw 'WhatsApp configuration could not be read. Complete pairing/configuration before installing the task.'
                }
                if ($null -eq $config -or
                    $null -eq $config.PSObject.Properties['group_id'] -or
                    $config.group_id -isnot [string] -or
                    [string]::IsNullOrWhiteSpace($config.group_id) -or
                    $null -eq $config.PSObject.Properties['node_executable'] -or
                    $config.node_executable -isnot [string] -or
                    [string]::IsNullOrWhiteSpace($config.node_executable)) {
                    throw 'WhatsApp configuration requires a nonempty group_id and node_executable. Complete pairing/configuration before installing the task.'
                }
                if (-not (Test-Path -LiteralPath $config.node_executable -PathType Leaf)) {
                    throw 'The configured WhatsApp Node executable is missing. Complete pairing/configuration before installing the task.'
                }
                $sessionPath = Join-Path $projectRoot 'runtime\whatsapp\auth\session-church-songs'
                if (-not (Test-Path -LiteralPath $sessionPath -PathType Container)) {
                    throw 'The WhatsApp linked session is missing. Complete interactive pairing/configuration before installing the task.'
                }
            } else {
                $tokenPath = Join-Path $projectRoot 'token.json'
                if (-not (Test-Path -LiteralPath $tokenPath -PathType Leaf)) {
                    throw 'token.json is missing. Complete manual Google sign-in using the application before installing unattended operation.'
                }
            }

            $user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
            $taskAction = New-ScheduledTaskAction -Execute $pythonPath -Argument $workerArguments -WorkingDirectory $projectRoot
            $trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
            $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
            $settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew `
                -ExecutionTimeLimit ([TimeSpan]::Zero) `
                -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) `
                -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
            $definition = New-ScheduledTask -Action $taskAction -Trigger $trigger `
                -Principal $principal -Settings $settings `
                -Description $taskDescription
            # Do not force creation when absent: if another task claims the name
            # after our lookup, registration must fail rather than overwrite it.
            if ($null -eq $existing) {
                Register-ScheduledTask -TaskName $TaskName -TaskPath $taskPath -InputObject $definition -ErrorAction Stop | Out-Null
            }
            else {
                # Set updates the matching existing task without unconditional
                # name replacement by Register-ScheduledTask -Force.
                Set-ScheduledTask -TaskName $TaskName -TaskPath $taskPath -Action $taskAction `
                    -Trigger $trigger -Principal $principal -Settings $settings -ErrorAction Stop | Out-Null
            }
            Start-ScheduledTask -TaskName $TaskName -TaskPath $taskPath -ErrorAction Stop
            Write-Output "Installed and requested start of task '$TaskName'."
            Show-ProjectTask
        }
        'Start' {
            if ($null -eq $existing) {
                throw "Task '$TaskName' is not installed. Run -Action Install first."
            }
            Start-ScheduledTask -TaskName $TaskName -TaskPath $taskPath -ErrorAction Stop
            Write-Output "Requested start of task '$TaskName'."
            Show-ProjectTask
        }
        'Stop' {
            if ($null -eq $existing) {
                throw "Task '$TaskName' is not installed."
            }
            Stop-ScheduledTask -TaskName $TaskName -TaskPath $taskPath -ErrorAction Stop
            Write-Output "Requested stop of task '$TaskName'. Review any interrupted publication before retrying."
            Show-ProjectTask
        }
        'Uninstall' {
            if ($null -eq $existing) {
                Write-Output "Task '$TaskName' is not installed; nothing to remove."
            }
            else {
                Stop-ScheduledTask -TaskName $TaskName -TaskPath $taskPath -ErrorAction Stop
                Unregister-ScheduledTask -TaskName $TaskName -TaskPath $taskPath -Confirm:$false -ErrorAction Stop
                Write-Output "Removed task '$TaskName'. Job data and logs were retained."
            }
        }
    }
}
catch {
    Write-Error -Message ("Scheduled task operation failed: {0}" -f $_.Exception.Message) -ErrorAction Continue
    exit 1
}
