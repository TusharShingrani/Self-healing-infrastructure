#Requires -Version 7.3
[CmdletBinding()]
param(
    [Parameter(Mandatory)] [ValidatePattern('^[A-Za-z0-9_][A-Za-z0-9_.@-]*$')] [string] $SshTarget,
    [Parameter(Mandatory)] [string] $IdentityFile,
    [Parameter(Mandatory)] [string] $KnownHostsFile,
    [Parameter(Mandatory)] [ValidatePattern('^[A-Za-z0-9.-]+$')] [string] $MonitorHost,
    [Parameter(Mandatory)] [ValidateNotNullOrEmpty()] [string] $Actor
)

$ErrorActionPreference = 'Stop'
$PSNativeCommandArgumentPassing = 'Standard'
$ssh = (Get-Command ssh -CommandType Application).Source
$identity = (Get-Item -LiteralPath $IdentityFile).FullName
$knownHosts = (Get-Item -LiteralPath $KnownHostsFile).FullName
$sshOptions = @(
    '-o', 'BatchMode=yes', '-o', 'IdentitiesOnly=yes',
    '-o', 'StrictHostKeyChecking=yes', '-o', 'ConnectTimeout=8',
    '-o', ('UserKnownHostsFile="{0}"' -f $knownHosts), '-i', $identity
)

Write-Host 'Checking SSH and the demo runner on the management VM...'
& $ssh @sshOptions $SshTarget 'test -f ~/projects/platform-tuning-engine/experiments/video_demo.py'
if ($LASTEXITCODE -ne 0) {
    throw 'SSH or the demo runner check failed. Check VPN access, the pinned SSH host key and the management checkout.'
}

$ports = @(8085, 8086, 3000)
$forwardOptions = @(
    '-N', '-o', 'ExitOnForwardFailure=yes', '-o', 'ServerAliveInterval=20',
    '-L', '[::1]:8085:127.0.0.1:8085', '-L', '[::1]:8086:127.0.0.1:8086',
    '-L', "[::1]:3000:${MonitorHost}:3000"
)
$startInfo = [System.Diagnostics.ProcessStartInfo]::new($ssh)
$startInfo.UseShellExecute = $false
$startInfo.CreateNoWindow = $true
foreach ($argument in ($sshOptions + $forwardOptions + @($SshTarget))) {
    $startInfo.ArgumentList.Add($argument)
}

$tunnel = [System.Diagnostics.Process]::Start($startInfo)
try {
    $deadline = [DateTime]::UtcNow.AddSeconds(12)
    do {
        if ($tunnel.HasExited) { throw 'The SSH tunnel exited. Check whether ports 8085, 8086 or 3000 are already in use.' }
        $listeners = @(Get-NetTCPConnection -LocalAddress '::1' -LocalPort $ports -State Listen -OwningProcess $tunnel.Id -ErrorAction SilentlyContinue)
        if ($listeners.Count -eq $ports.Count) { break }
        Start-Sleep -Milliseconds 250
    } while ([DateTime]::UtcNow -lt $deadline)
    if ($listeners.Count -ne $ports.Count) { throw 'The SSH tunnel did not bind all three local ports.' }

    Start-Process 'http://localhost:8086/'
    Start-Process 'http://localhost:8085/'
    Start-Process 'http://localhost:3000/d/platform-mapek'
    Write-Host 'Sign in with your existing private operator token if prompted. Start your screen recorder separately.'

    $quotedActor = "'" + $Actor.Replace("'", "'\''") + "'"
    while ($true) {
        Write-Host '1 = Reviewed run (approve in the console within about 15 seconds)'
        Write-Host '2 = Automatic run (requires an already qualified procedure)'
        Write-Host '3 = Finish and close the demo tunnels'
        $choice = Read-Host 'Choose 1, 2 or 3'
        if ($choice -eq '3') { break }
        if ($choice -notin @('1', '2')) { continue }
        if ($tunnel.HasExited) { throw 'The SSH tunnel disconnected. Restart the launcher before running another demo.' }
        $mode = if ($choice -eq '1') { 'reviewed' } else { 'automatic' }
        & $ssh @sshOptions $SshTarget "cd ~/projects/platform-tuning-engine && python3 -u experiments/video_demo.py $mode --actor $quotedActor"
        if ($LASTEXITCODE -ne 0) { Write-Warning 'The demo runner failed or refused the run. Check the terminal output.' }
        else { Write-Host 'Run passed. Keep the terminal output visible in your recording.' }
    }
} finally {
    if (-not $tunnel.HasExited) { $tunnel.Kill() }
    $tunnel.Dispose()
}
