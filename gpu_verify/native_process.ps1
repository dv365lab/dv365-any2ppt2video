# Native stdout/stderr logger for Windows PowerShell 5.1 and PowerShell 7.
# Async reads drain both pipes; native stderr is logged as text, not a PS error.
function ConvertTo-NativeArgument([AllowEmptyString()][string]$Argument) {
    if ($Argument.Length -gt 0 -and $Argument -notmatch '[\s"]') { return $Argument }
    $escaped = [regex]::Replace($Argument, '(\\*)"', '${1}${1}\"')
    $escaped = [regex]::Replace($escaped, '(\\+)$', '${1}${1}')
    return '"' + $escaped + '"'
}

function Invoke-LoggedProcess {
    param(
        [Parameter(Mandatory=$true)][string]$Executable,
        [string[]]$ArgumentList = @(),
        [string]$WorkingDirectory = "",
        [Parameter(Mandatory=$true)][string]$LogPath
    )
    $resolved = (Get-Command $Executable -CommandType Application -ErrorAction Stop).Source
    $start = New-Object Diagnostics.ProcessStartInfo
    $start.FileName = $resolved
    $start.Arguments = (($ArgumentList | ForEach-Object { ConvertTo-NativeArgument $_ }) -join ' ')
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    $start.StandardOutputEncoding = New-Object Text.UTF8Encoding($false)
    $start.StandardErrorEncoding = New-Object Text.UTF8Encoding($false)
    if ($WorkingDirectory) { $start.WorkingDirectory = $WorkingDirectory }
    $encoding = New-Object Text.UTF8Encoding($false)
    [IO.File]::AppendAllText($LogPath, "`r`n[$(Get-Date -Format o)] COMMAND $resolved $($start.Arguments)`r`n", $encoding)
    $process = New-Object Diagnostics.Process
    $process.StartInfo = $start
    try {
        [void]$process.Start()
        $stdout = $process.StandardOutput.ReadLineAsync()
        $stderr = $process.StandardError.ReadLineAsync()
        while ($null -ne $stdout -or $null -ne $stderr) {
            $progress = $false
            if ($null -ne $stdout -and $stdout.IsCompleted) {
                $line = $stdout.GetAwaiter().GetResult()
                if ($null -eq $line) { $stdout = $null }
                else {
                    [IO.File]::AppendAllText($LogPath, "[stdout] $line`r`n", $encoding)
                    Write-Host $line
                    $stdout = $process.StandardOutput.ReadLineAsync()
                }
                $progress = $true
            }
            if ($null -ne $stderr -and $stderr.IsCompleted) {
                $line = $stderr.GetAwaiter().GetResult()
                if ($null -eq $line) { $stderr = $null }
                else {
                    [IO.File]::AppendAllText($LogPath, "[stderr] $line`r`n", $encoding)
                    Write-Host $line
                    $stderr = $process.StandardError.ReadLineAsync()
                }
                $progress = $true
            }
            if (-not $progress) { Start-Sleep -Milliseconds 15 }
        }
        $process.WaitForExit()
        $code = $process.ExitCode
        [IO.File]::AppendAllText($LogPath, "[exit] $code`r`n", $encoding)
        if ($code -ne 0) { throw "$resolved exited $code; native output: $LogPath" }
    } finally { $process.Dispose() }
}
