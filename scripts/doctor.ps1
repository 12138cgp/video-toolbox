param(
    [string]$Python = $env:VIDEO_TOOLBOX_PYTHON
)

$ErrorActionPreference = 'Stop'
$ProjectRoot = Split-Path -Parent $PSScriptRoot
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
    throw 'Python 3.12 was not found. Install Python with Tk, create .venv, or set VIDEO_TOOLBOX_PYTHON.'
}

function Invoke-ProjectPython {
    param([Parameter(ValueFromRemainingArguments = $true)][string[]]$Arguments)
    & $script:PythonLauncher @script:PythonPrefix @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Python check failed with exit code $LASTEXITCODE" }
}

function Invoke-ToolVersion {
    param([string]$Path, [string]$Label)
    $Output = & $Path -hide_banner -version 2>&1
    if ($LASTEXITCODE -ne 0) { throw "$Label failed with exit code $LASTEXITCODE" }
    Write-Host ("{0}: {1}" -f $Label, ($Output | Select-Object -First 1))
}

Write-Host '== Python and Tk =='
Invoke-ProjectPython -c "import sys, tkinter; assert sys.version_info[:2] == (3, 12), 'Use Python 3.12'; print(sys.version); print('Tk', tkinter.TkVersion)"

Write-Host "`n== Source and metadata =="
$SourceCheck = @'
import pathlib,sys
root=pathlib.Path(sys.argv[1])
for name in ('video_normalizer.py','nvenc_support.py','duration_stats.py','video_concat.py','folder_picker.py','cover_editor.py','guided_tour.py','tutorial.py','update_ui.py','update_release.py','update_install.py','build.py'):
    path=root/name
    compile(path.read_bytes(),str(path),'exec')
    print(name+': syntax OK')
for name in ('LICENSE','NOTICE','THIRD_PARTY_NOTICES.md','assets/guide/tutorial.mp4','assets/guide/player.html','assets/cover-batch/cover-guide.js','vendor/ffmpeg/BUILD_INFO.txt','vendor/ffmpeg/LICENSE.txt','vendor/ffmpeg/compat/BUILD_INFO.txt','vendor/ffmpeg/compat/LICENSE.txt','vendor/ffmpeg/compat/GYAN-README.txt'):
    path=root/name
    assert path.is_file() and path.stat().st_size, 'Missing or empty: '+name
sys.path.insert(0,str(root))
import build
for role,folder in (('modern',build.FFMPEG_DIR),('compat',build.FFMPEG_COMPAT_DIR)):
    info=build.read_build_info(folder/'BUILD_INFO.txt')
    assert info.get('role')==role, 'Incorrect FFmpeg role metadata'
    for name in (('ffmpeg.exe','ffprobe.exe') if role=='modern' else ('ffmpeg.exe',)):
        path=folder/name
        if path.exists(): build.verify_tool_hash(path,info,name.replace('.exe','_sha256'),role+' '+name)
print('Present vendor tools: pinned SHA-256 OK')
'@
Invoke-ProjectPython -c $SourceCheck $ProjectRoot

Write-Host "`n== FFmpeg tools =="
$ModernFfmpeg = Join-Path $FfmpegRoot 'ffmpeg.exe'
$ModernFfprobe = Join-Path $FfmpegRoot 'ffprobe.exe'
$HasFfmpeg = Test-Path -LiteralPath $ModernFfmpeg -PathType Leaf
$HasFfprobe = Test-Path -LiteralPath $ModernFfprobe -PathType Leaf
if ($HasFfmpeg -xor $HasFfprobe) {
    throw 'The vendor tool pair is incomplete. Run scripts/setup-ffmpeg.ps1 to repair it.'
}
if ($HasFfmpeg -and $HasFfprobe) {
    Invoke-ToolVersion $ModernFfmpeg 'Pinned FFmpeg'
    Invoke-ToolVersion $ModernFfprobe 'Pinned ffprobe'
} else {
    $SystemFfmpeg = Get-Command ffmpeg -CommandType Application -ErrorAction SilentlyContinue
    $SystemFfprobe = Get-Command ffprobe -CommandType Application -ErrorAction SilentlyContinue
    if (-not $SystemFfmpeg -or -not $SystemFfprobe) {
        throw 'FFmpeg and ffprobe are missing. Explicitly run scripts/setup-ffmpeg.ps1, or install both on PATH.'
    }
    Invoke-ToolVersion $SystemFfmpeg.Source 'System FFmpeg'
    Invoke-ToolVersion $SystemFfprobe.Source 'System ffprobe'
    Write-Warning 'Source execution can use PATH tools. Packaging and the full tests require the pinned vendor tools.'
}
$CompatFfmpeg = Join-Path $FfmpegRoot 'compat\ffmpeg.exe'
if (Test-Path -LiteralPath $CompatFfmpeg -PathType Leaf) {
    Invoke-ToolVersion $CompatFfmpeg 'Compatibility FFmpeg'
} else {
    Write-Warning 'Optional compatibility FFmpeg is absent. Run scripts/setup-ffmpeg.ps1 before packaging/full tests.'
}
Write-Host "`nEnvironment checks passed. GPU support is tested separately by scripts/self-check.ps1."
