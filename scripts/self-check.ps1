param(
    [string]$Python = $env:VIDEO_TOOLBOX_PYTHON
)

$ErrorActionPreference = 'Stop'
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$FfmpegRoot = Join-Path $ProjectRoot 'vendor\ffmpeg'
$Source = Join-Path $ProjectRoot 'video_normalizer.py'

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

$env:PATH = "$FfmpegRoot;$env:PATH"
& $PythonLauncher @PythonPrefix $Source --check
exit $LASTEXITCODE
