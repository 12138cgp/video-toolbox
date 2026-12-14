param(
    [string]$Python = $env:VIDEO_TOOLBOX_PYTHON,
    [string[]]$Suite = @(
        't_duration.py', 't_nvenc.py', 't_concat.py', 't_concat_ui.py', 'qa.py', 't_rn.py', 't_cv.py', 't_cvq.py', 't_cvx.py',
        't_mark.py', 't_fix.py', 't_ext.py', 't_ext2.py', 't_out.py', 't_folder_picker.py',
        't_update_release.py', 't_update_install.py', 't_update_ui.py',
        't_batch_integrity.py', 't_normalize_safety.py', 't_guided_tour.py', 't_guide_integration.py'
    )
)

$ErrorActionPreference = 'Stop'
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$TestRoot = Join-Path $ProjectRoot 'tests'
$FfmpegRoot = Join-Path $ProjectRoot 'vendor\ffmpeg'

$ProjectPython = Join-Path $ProjectRoot '.venv\Scripts\python.exe'
if ($Python) {
    $PythonLauncher = $Python
    $PythonPrefix = @()
} elseif (Test-Path -LiteralPath $ProjectPython) {
    $PythonLauncher = $ProjectPython
    $PythonPrefix = @()
} elseif (Get-Command py -ErrorAction SilentlyContinue) {
    $PythonLauncher = 'py'
    $PythonPrefix = @('-3.12')
} elseif (Get-Command python -ErrorAction SilentlyContinue) {
    $PythonLauncher = (Get-Command python).Source
    $PythonPrefix = @()
} else {
    throw 'Python 3.12 was not found. Set VIDEO_TOOLBOX_PYTHON to python.exe.'
}

if (-not (Test-Path -LiteralPath (Join-Path $FfmpegRoot 'ffmpeg.exe'))) {
    throw "Pinned FFmpeg is missing. Run scripts/setup-ffmpeg.ps1 first: $FfmpegRoot"
}
$env:PATH = "$FfmpegRoot;$env:PATH"
$env:PYTHONPATH = $ProjectRoot
$env:VIDEO_TOOLBOX_TEST_ROOT = Join-Path $TestRoot '.work'
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONUTF8 = '1'

$Failures = @()
foreach ($Name in $Suite) {
    $Path = Join-Path $TestRoot $Name
    if (-not (Test-Path -LiteralPath $Path)) {
        $Failures += "$Name (missing)"
        continue
    }
    Write-Host "`n========== $Name =========="
    & $PythonLauncher @PythonPrefix -u $Path
    if ($LASTEXITCODE -ne 0) {
        $Failures += "$Name (exit $LASTEXITCODE)"
    }
}

if ($Failures.Count -gt 0) {
    throw ('Test failures: ' + ($Failures -join ', '))
}
Write-Host "`nAll requested suites passed."
