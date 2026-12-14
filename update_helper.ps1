# Runs only from the private staging directory created by update_install.py.
param([switch]$Recover)
$ErrorActionPreference = 'Stop'
$work = [IO.Path]::GetFullPath($PSScriptRoot)
$root = [IO.Directory]::GetParent($work).FullName
if ([IO.Path]::GetFileName($work) -notmatch '^\.vt-update-[a-z0-9_]+$') {
    throw 'Unexpected update directory.'
}
$plan = Get-Content -LiteralPath (Join-Path $work 'plan.json') -Raw -Encoding UTF8 | ConvertFrom-Json
if ([IO.Path]::GetFileName($plan.exe) -cne $plan.exe -or $plan.exe -notlike '*.exe') {
    throw 'Invalid executable name.'
}
$program = Join-Path $root $plan.exe
$newRoot = Join-Path $work 'new'
$backupRoot = Join-Path $work 'backup'
$cleanup = $false

function Get-Target([string]$Relative) {
    $path = [IO.Path]::GetFullPath([IO.Path]::Combine($root, $Relative))
    if (-not $path.StartsWith($root.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase) -or
        [IO.Path]::IsPathRooted($Relative) -or $Relative.Contains(':') -or $Relative.Split('\') -contains '..') {
        throw 'Invalid update target.'
    }
    $cursor = $path
    while ($cursor -ne $root) {
        if (Test-Path -LiteralPath $cursor) {
            if (((Get-Item -Force -LiteralPath $cursor).Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
                throw "更新目标被重定向：$cursor"
            }
        }
        $cursor = [IO.Path]::GetDirectoryName($cursor)
    }
    return $path
}

function Restore-Previous {
    $changes = @($plan.changes)
    [Array]::Reverse($changes)
    foreach ($change in $changes) {
        $target = Get-Target $change.relative
        $saved = Join-Path $backupRoot $change.relative
        $staged = Join-Path $newRoot $change.relative
        if ([IO.File]::Exists($saved)) {
            if ([IO.File]::Exists($target)) {
                [IO.File]::Replace($saved, $target, $staged, $true)
            } else {
                [IO.File]::Move($saved, $target)
            }
        } elseif ($null -eq $change.original -and -not [IO.File]::Exists($staged) -and [IO.File]::Exists($target)) {
            # A missing staged file means this transaction already moved it into place.
            [IO.File]::Move($target, $staged)
        }
    }
}

function Start-Application {
    $start = New-Object Diagnostics.ProcessStartInfo
    $start.FileName = $program
    $start.WorkingDirectory = $root
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.EnvironmentVariables['PYINSTALLER_RESET_ENVIRONMENT'] = '1'
    return [Diagnostics.Process]::Start($start)
}

function Get-OriginalHash([string]$path) {
    $file = [IO.File]::OpenRead($path)
    $sha256 = [Security.Cryptography.SHA256]::Create()
    try {
        return [BitConverter]::ToString($sha256.ComputeHash($file)).Replace('-', '')
    } finally {
        $file.Dispose()
        $sha256.Dispose()
    }
}

function Report-Failure([string]$details) {
    # Also retain a failure report for unattended sessions.
    $log = Join-Path $root 'video-toolbox-update-error.log'
    try { [IO.File]::WriteAllText($log, $details) } catch {}
    Add-Type -AssemblyName System.Windows.Forms
    [void][Windows.Forms.MessageBox]::Show($details, '视频工具箱更新', 'OK', 'Warning')
}

$parentExited = $false
$installLock = $null
try {
    if ($Recover) {
        $created = $false
        $installLock = [Threading.Mutex]::new($false, $plan.mutex, [ref]$created)
        if (-not $created) { throw '另一个更新助手正在运行。' }
        Restore-Previous
        $cleanup = $true
    } else {
        $installLock = [Threading.Mutex]::OpenExisting($plan.mutex)
        [IO.File]::WriteAllText((Join-Path $work 'ready'), [string]$PID)
        $parentProcess = Get-Process -Id $plan.pid -ErrorAction SilentlyContinue
        if ($parentProcess -and -not $parentProcess.WaitForExit(120000)) {
            throw '工具箱仍在运行，更新未开始。'
        }
        $parentExited = $true
        foreach ($change in $plan.changes) {
            $target = Get-Target $change.relative
            $source = Join-Path $newRoot $change.relative
            $backup = Join-Path $backupRoot $change.relative
            [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($target))
            if ($null -eq $change.original) {
                [IO.File]::Move($source, $target)
            } else {
                if ((Get-OriginalHash $target) -ne $change.original) {
                    throw "安装文件已发生变化：$target"
                }
                [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($backup))
                # The onefile bootloader can keep the old EXE open briefly after its app exits.
                $deadline = [DateTime]::UtcNow.AddSeconds(8)
                while ($true) {
                    try {
                        [IO.File]::Replace($source, $target, $backup, $true)
                        break
                    } catch [IO.IOException] {
                        if ([DateTime]::UtcNow -ge $deadline) { throw }
                        Start-Sleep -Milliseconds 200
                    }
                }
            }
        }
        $updated = Start-Application
        if ($updated.WaitForExit(5000) -and $updated.ExitCode -ne 0) {
            throw "新版启动失败（退出码 $($updated.ExitCode)）。"
        }
        $cleanup = $true
    }
} catch {
    $reason = $_.Exception.Message
    if ($Recover -or -not $installLock) { throw }
    try {
        Restore-Previous
        $cleanup = $true
        if ($parentExited) { [void](Start-Application) }
        $details = "更新未完成，原版文件已保留。$([Environment]::NewLine)$reason"
    } catch {
        $cleanup = $false
        $details = "更新未完成。请关闭工具箱后，从以下目录运行 install.ps1 -Recover 恢复原版：$([Environment]::NewLine)$work$([Environment]::NewLine)$reason$([Environment]::NewLine)$($_.Exception.Message)"
    }
    Report-Failure $details
} finally {
    if ($installLock) { $installLock.Dispose() }
    if ($cleanup -and [IO.Path]::GetDirectoryName($work) -eq $root) {
        try { [IO.Directory]::Delete($work, $true) } catch {}
    }
}
