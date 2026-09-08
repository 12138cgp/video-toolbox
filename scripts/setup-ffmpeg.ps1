param(
    # Optional directory containing the exact official ZIP names for offline use.
    [string]$PackageDirectory
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$ProjectRoot = [IO.Path]::GetFullPath((Split-Path -Parent $PSScriptRoot))
$VendorRoot = Join-Path $ProjectRoot 'vendor\ffmpeg'
$ScratchRoot = $null
$Installed = @()
$Backups = @()
$PreserveScratch = $false

function Assert-ProjectPath {
    param([string]$Path)
    $Full = [IO.Path]::GetFullPath($Path)
    $Prefix = $ProjectRoot.TrimEnd('\', '/') + [IO.Path]::DirectorySeparatorChar
    if (-not $Full.StartsWith($Prefix, [StringComparison]::OrdinalIgnoreCase)) {
        throw "Refusing a path outside this project: $Full"
    }
    $Cursor = $Full
    while ($Cursor -and $Cursor.Length -ge $ProjectRoot.Length) {
        if (Test-Path -LiteralPath $Cursor) {
            $Item = Get-Item -LiteralPath $Cursor -Force
            if (($Item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
                throw "Refusing a linked or redirected path: $Cursor"
            }
        }
        if ($Cursor -eq $ProjectRoot) { break }
        $Cursor = Split-Path -Parent $Cursor
    }
    return $Full
}

function Read-BuildInfo {
    param([string]$Path)
    $Info = @{}
    foreach ($Line in Get-Content -LiteralPath $Path -Encoding UTF8) {
        $Text = $Line.Trim()
        if (-not $Text -or $Text.StartsWith('#') -or -not $Text.Contains('=')) { continue }
        $Pair = $Text.Split('=', 2)
        $Key = $Pair[0].Trim().ToLowerInvariant()
        if ($Info.ContainsKey($Key)) { throw "Duplicate metadata key in ${Path}: $Key" }
        $Info[$Key] = $Pair[1].Trim()
    }
    return $Info
}

function Test-ExpectedHash {
    param([string]$Path, [string]$Expected)
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $false }
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash -eq $Expected
}

function Assert-ExpectedHash {
    param([string]$Path, [string]$Expected)
    $Actual = (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash
    if ($Actual -ne $Expected) { throw "SHA-256 mismatch for ${Path}: expected $Expected, got $Actual" }
}

function Expand-SelectedTools {
    param([string]$ZipPath, [string]$Stage, [string]$PackageStem, [string[]]$Names)
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $Archive = [IO.Compression.ZipFile]::OpenRead($ZipPath)
    try {
        # Inspect every path before extraction; only named binaries are written.
        foreach ($Entry in $Archive.Entries) {
            $Name = $Entry.FullName.Replace('\', '/')
            if ($Name.StartsWith('/') -or $Name.Contains(':') -or ($Name.Split('/') -contains '..')) {
                throw "Unsafe ZIP member: $Name"
            }
        }
        foreach ($Name in $Names) {
            $Member = "$PackageStem/bin/$Name"
            $Matches = @($Archive.Entries | Where-Object { $_.FullName.Replace('\', '/') -ceq $Member })
            if ($Matches.Count -ne 1) { throw "Expected exactly one ZIP member: $Member" }
            $Target = Assert-ProjectPath (Join-Path $Stage $Name)
            [IO.Compression.ZipFileExtensions]::ExtractToFile($Matches[0], $Target, $false)
        }
    } finally {
        $Archive.Dispose()
    }
}

function Remove-Scratch {
    param([string]$Path)
    $Full = Assert-ProjectPath $Path
    $ExpectedParent = Assert-ProjectPath (Join-Path $ProjectRoot 'build')
    if ((Split-Path -Parent $Full) -ne $ExpectedParent -or (Split-Path -Leaf $Full) -notlike 'ffmpeg-setup-*') {
        throw "Refusing to remove an unexpected temporary directory: $Full"
    }
    Remove-Item -LiteralPath $Full -Recurse -Force
}

$Plans = @()
foreach ($Role in @('modern', 'compat')) {
    $TargetRoot = if ($Role -eq 'modern') { $VendorRoot } else { Join-Path $VendorRoot 'compat' }
    $TargetRoot = Assert-ProjectPath $TargetRoot
    $Info = Read-BuildInfo (Join-Path $TargetRoot 'BUILD_INFO.txt')
    if ($Info['role'] -ne $Role) { throw "Unexpected BUILD_INFO role: $TargetRoot" }
    foreach ($Key in @('version', 'download_url', 'package_sha256', 'ffmpeg_sha256')) {
        if (-not $Info.ContainsKey($Key)) { throw "Missing metadata ${Key}: $TargetRoot" }
    }
    if ($Info['version'] -notmatch '^\d+\.\d+(\.\d+)?$') { throw 'Invalid pinned FFmpeg version.' }
    $ZipName = 'ffmpeg-' + $Info['version'] + '-essentials_build.zip'
    $OfficialUrl = 'https://github.com/GyanD/codexffmpeg/releases/download/' + $Info['version'] + '/' + $ZipName
    if ($Info['download_url'] -cne $OfficialUrl) { throw "Only the pinned Gyan release URL is accepted: $OfficialUrl" }
    $Names = if ($Role -eq 'modern') { @('ffmpeg.exe', 'ffprobe.exe') } else { @('ffmpeg.exe') }
    $HashKeys = @('package_sha256') + @($Names | ForEach-Object { $_.Replace('.exe', '_sha256') })
    foreach ($Key in $HashKeys) {
        if ([string]$Info[$Key] -notmatch '^[0-9a-fA-F]{64}$') { throw "Invalid SHA-256 metadata ${Key}: $TargetRoot" }
    }
    $NeedsInstall = $false
    foreach ($Name in $Names) {
        $Path = Assert-ProjectPath (Join-Path $TargetRoot $Name)
        if ((Test-Path -LiteralPath $Path) -and -not (Test-Path -LiteralPath $Path -PathType Leaf)) {
            throw "An executable destination is occupied by a directory: $Path"
        }
        if (-not (Test-ExpectedHash $Path $Info[$Name.Replace('.exe', '_sha256')])) { $NeedsInstall = $true }
    }
    if (-not $NeedsInstall) {
        Write-Host "$Role FFmpeg $($Info['version']): already installed; SHA-256 OK."
        continue
    }
    $Plans += [PSCustomObject]@{ Role=$Role; Info=$Info; TargetRoot=$TargetRoot; Names=$Names; ZipName=$ZipName; Stage=$null }
}

if ($Plans.Count -eq 0) { Write-Host 'All pinned tools are ready. No download needed.'; exit 0 }
if ($PackageDirectory) {
    $PackageDirectory = (Resolve-Path -LiteralPath $PackageDirectory).Path
    if (-not (Test-Path -LiteralPath $PackageDirectory -PathType Container)) { throw 'PackageDirectory must be a directory.' }
}

try {
    $BuildRoot = Assert-ProjectPath (Join-Path $ProjectRoot 'build')
    [IO.Directory]::CreateDirectory($BuildRoot) | Out-Null
    $ScratchRoot = Assert-ProjectPath (Join-Path $BuildRoot ('ffmpeg-setup-' + [Guid]::NewGuid().ToString('N')))
    [IO.Directory]::CreateDirectory($ScratchRoot) | Out-Null
    foreach ($Plan in $Plans) {
        $Plan.Stage = Assert-ProjectPath (Join-Path $ScratchRoot $Plan.Role)
        [IO.Directory]::CreateDirectory($Plan.Stage) | Out-Null
        $ZipPath = Assert-ProjectPath (Join-Path $ScratchRoot $Plan.ZipName)
        if ($PackageDirectory) {
            $ExistingZip = Join-Path $PackageDirectory $Plan.ZipName
            Assert-ExpectedHash $ExistingZip $Plan.Info['package_sha256']
            Copy-Item -LiteralPath $ExistingZip -Destination $ZipPath
        } else {
            Write-Host "Downloading $($Plan.Info['download_url'])"
            # No certificate bypasses, mirrors, or unpinned 'latest' URLs.
            [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
            $OldProgress = $ProgressPreference
            try {
                $ProgressPreference = 'SilentlyContinue'
                Invoke-WebRequest -Uri $Plan.Info['download_url'] -OutFile $ZipPath -UseBasicParsing -TimeoutSec 600
            } finally { $ProgressPreference = $OldProgress }
        }
        Assert-ExpectedHash $ZipPath $Plan.Info['package_sha256']
        Expand-SelectedTools $ZipPath $Plan.Stage ([IO.Path]::GetFileNameWithoutExtension($Plan.ZipName)) $Plan.Names
        foreach ($Name in $Plan.Names) {
            Assert-ExpectedHash (Join-Path $Plan.Stage $Name) $Plan.Info[$Name.Replace('.exe', '_sha256')]
        }
        Write-Host "$($Plan.Role): archive and extracted executable hashes verified."
    }

    # Both downloads and all extracted executables are verified before touching
    # any installed tool. Per-file backups allow rollback if a move fails.
    foreach ($Plan in $Plans) {
        foreach ($Name in $Plan.Names) {
            $Target = Assert-ProjectPath (Join-Path $Plan.TargetRoot $Name)
            # A valid sibling tool does not need replacement when only one
            # executable in this role was missing or damaged.
            if (Test-ExpectedHash $Target $Plan.Info[$Name.Replace('.exe', '_sha256')]) { continue }
            if (Test-Path -LiteralPath $Target) {
                $Backup = Assert-ProjectPath (Join-Path $Plan.Stage ($Name + '.previous'))
                Move-Item -LiteralPath $Target -Destination $Backup
                $Backups += [PSCustomObject]@{ Source=$Backup; Target=$Target }
            }
            Move-Item -LiteralPath (Join-Path $Plan.Stage $Name) -Destination $Target
            $Installed += $Target
        }
    }
    Write-Host 'Pinned FFmpeg tools installed. Run scripts/doctor.ps1 to check the environment.'
} catch {
    $Failure = $_
    $RollbackErrors = @()
    foreach ($Target in $Installed) {
        try {
            $SafeTarget = Assert-ProjectPath $Target
            if (Test-Path -LiteralPath $SafeTarget) { Remove-Item -LiteralPath $SafeTarget -Force }
        } catch { $RollbackErrors += $_.Exception.Message }
    }
    foreach ($Backup in $Backups) {
        try {
            $SafeTarget = Assert-ProjectPath $Backup.Target
            if (Test-Path -LiteralPath $Backup.Source) { Move-Item -LiteralPath $Backup.Source -Destination $SafeTarget }
        } catch { $RollbackErrors += $_.Exception.Message }
    }
    if ($RollbackErrors.Count -gt 0) {
        $PreserveScratch = $true
        Write-Warning ("Rollback could not finish; backups retained in $ScratchRoot. " + ($RollbackErrors -join '; '))
    }
    throw $Failure
} finally {
    if (-not $PreserveScratch -and $ScratchRoot -and (Test-Path -LiteralPath $ScratchRoot)) { Remove-Scratch $ScratchRoot }
}
