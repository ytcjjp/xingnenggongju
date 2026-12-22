param([switch]$Preview)

$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$work = Join-Path $root '.build'
$dist = if ($Preview) { Join-Path $work 'preview' } else { $root }
$bundle = if ($Preview) { Join-Path $work 'bundle-preview' } else { Join-Path $work 'bundle' }
$venv = Join-Path $root '..\..\.toolchain\perf-venv'
if (-not (Test-Path -LiteralPath (Join-Path $venv 'Scripts\python.exe'))) {
    $venv = Join-Path $work 'venv'
}
$python = Join-Path $venv 'Scripts\python.exe'
$app = Join-Path $root 'app.py'
# Read UTF-8 explicitly, including on Windows PowerShell 5.1.
$title = [regex]::Match((Get-Content -Raw -Encoding UTF8 -LiteralPath $app), '(?m)^TITLE = "([^"]+)"').Groups[1].Value
if ($title -notmatch '^[\p{L}\p{N}._-]+$') { throw 'Invalid application title.' }

function Invoke-PackagedCheck([string]$Check) {
    $result = Join-Path $dist ".build\checks\$Check.json"
    if (Test-Path -LiteralPath $result -PathType Leaf) { Remove-Item -LiteralPath $result -Force }
    $process = Start-Process -FilePath $exe -WorkingDirectory $dist -ArgumentList "--$Check" -WindowStyle Hidden -PassThru
    if (-not $process.WaitForExit(120000)) {
        if (-not $process.HasExited) { & taskkill.exe /PID $process.Id /T /F }
        throw "Timed out running --$Check"
    }
    if (-not (Test-Path -LiteralPath $result -PathType Leaf)) {
        throw "--$Check did not create $result (exit $($process.ExitCode))"
    }
    $outcome = Get-Content -Raw -Encoding UTF8 -LiteralPath $result | ConvertFrom-Json
    if ($process.ExitCode -ne 0 -or $outcome.success -isnot [bool] -or -not $outcome.success) {
        throw "--$Check failed (exit $($process.ExitCode)): $($outcome.error)"
    }
    Write-Host "PASS --$Check ($result)"
}

Push-Location -LiteralPath $root
$previousUtf8 = $env:PYTHONUTF8
$previousBytecode = $env:PYTHONDONTWRITEBYTECODE
try {
    $env:PYTHONUTF8 = '1'
    $env:PYTHONDONTWRITEBYTECODE = '1'
    if (-not (Test-Path -LiteralPath $python)) {
        & py -3.13 -m venv $venv
        if ($LASTEXITCODE) { throw 'Install Python 3.13 x64 with the py launcher.' }
    }
    & $python -c "import sys, sysconfig; assert sys.version_info[:2] == (3, 13) and sysconfig.get_platform() == 'win-amd64', 'Python 3.13 x64 required'"
    if ($LASTEXITCODE) { throw 'Python 3.13 x64 required.' }
    & $python -m pip install --quiet --disable-pip-version-check -r (Join-Path $root 'requirements-lock.txt')
    if ($LASTEXITCODE) { throw 'Could not install locked dependencies.' }
    & $python -m unittest discover -s $root -p 'test_*.py' -v
    if ($LASTEXITCODE) { throw 'Offline tests failed.' }

    $assets = @()
    foreach ($name in 'index.html', 'style.css', 'main.js', 'report.html', 'icon.ico', 'LICENSE') {
        $path = Join-Path $root $name
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "Missing $name" }
        $assets += @('--add-data', "$path;.")
    }
    # pytun-pmd3 loads this DLL by its relative path at import time.
    $wintun = (Resolve-Path -LiteralPath (Join-Path $venv 'Lib\site-packages\pytun_pmd3\wintun')).Path
    $assets += @('--add-binary', "$wintun\bin\amd64\wintun.dll;pytun_pmd3/wintun/bin/amd64",
                 '--add-data', "$wintun\LICENSE.txt;pytun_pmd3/wintun")
    # Version lookups in transitive packages such as pyimg4 require their dist-info.
    $options = @(
        '--onefile', '--noconfirm', '--windowed', '--noupx', '--name', $title,
        '--icon', (Join-Path $root 'icon.ico'), '--workpath', $bundle, '--specpath', $bundle,
        '--distpath', $dist, '--recursive-copy-metadata', 'pymobiledevice3',
        '--recursive-copy-metadata', 'pywebview', '--collect-data', 'pymobiledevice3',
        '--collect-data', 'developer_disk_image', '--exclude-module', 'av',
        '--exclude-module', 'IPython', '--exclude-module', 'matplotlib', '--exclude-module', 'tkinter'
    )
    & $python -m PyInstaller @options @assets $app
    if ($LASTEXITCODE) { throw 'EXE build failed.' }
    $exe = Join-Path $dist "$title.exe"
    $size = (Get-Item -LiteralPath $exe).Length
    if ($size -ge 95MB) { throw 'Executable must be below 95 MiB.' }
    Invoke-PackagedCheck 'self-test'
    if (-not $Preview) { Invoke-PackagedCheck 'ui-test' }
    Write-Host ('Verified {0} ({1:N2} MiB)' -f $exe, ($size / 1MB))
    Get-FileHash -LiteralPath $exe -Algorithm SHA256 | Format-List Path,Hash
} finally {
    $env:PYTHONUTF8 = $previousUtf8
    $env:PYTHONDONTWRITEBYTECODE = $previousBytecode
    Pop-Location
}
