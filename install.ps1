<#
.SYNOPSIS
  Set up agent-ops-toolkit in a virtual environment inside this folder, run the demo, print next steps.

.DESCRIPTION
  Creates .\.venv, installs this package into it, runs demo\run_demo.py.
  Network: pip only (it fetches the build tool, setuptools, from PyPI). Nothing else.
  Rights:  no administrator rights. Files this script creates: .venv, an editable-install marker
           (*.egg-info) and a temporary .tmp-demo folder, all inside this folder; .tmp-demo is
           removed afterwards. TEMP and TMP are pointed at .tmp-demo before the virtual environment
           and pip run, so their temporary files go there and not to the system temp folder, and are
           restored afterwards, as is the working directory. pip's cache is switched off so nothing
           lands in your user profile. If creating the environment or installing into it fails, the
           .venv this run made is removed. An existing .venv folder with no Windows Python in it
           (for example one made on Linux or WSL in a shared folder) is deleted and rebuilt.

  Run it from PowerShell in this folder:
      powershell -ExecutionPolicy Bypass -File .\install.ps1
  (-ExecutionPolicy Bypass applies to this one process only and changes no setting.)

.PARAMETER WithPsutil
  Also install psutil, which only the RAM governor in machine_guard needs.
#>
param([switch]$WithPsutil)

function Find-Python {
    $candidates = @(@('py', '-3'), @('python'), @('python3'))
    foreach ($c in $candidates) {
        if (-not (Get-Command $c[0] -ErrorAction SilentlyContinue)) { continue }
        $rest = @()
        if ($c.Length -gt 1) { $rest = $c[1..($c.Length - 1)] }
        try {
            $ok = & $c[0] @rest -c "import sys; print(int(sys.version_info >= (3, 10)))" 2>$null
            if ($LASTEXITCODE -eq 0 -and "$ok".Trim() -eq '1') { return ,$c }
        } catch { }
    }
    return $null
}

function Invoke-Checked {
    param([string]$Exe, [string[]]$CmdArgs)
    & $Exe @CmdArgs
    if ($LASTEXITCODE -ne 0) { throw "Command failed (exit $LASTEXITCODE): $Exe $($CmdArgs -join ' ')" }
}

# Everything below changes the session's working directory and TEMP/TMP; the finally block puts them back,
# so running this script inside an open PowerShell window leaves that window as it was.
$oldTemp = $env:TEMP
$oldTmp = $env:TMP
$oldNoCache = $env:PIP_NO_CACHE_DIR
$oldNoVersionCheck = $env:PIP_DISABLE_PIP_VERSION_CHECK
$here = $PSScriptRoot
$tmpDir = Join-Path $here '.tmp-demo'
$venvDir = Join-Path $here '.venv'
$venvPy = Join-Path $venvDir 'Scripts\python.exe'
$createdVenv = $false
$failed = $false
Push-Location -LiteralPath $here
try {
    $py = Find-Python
    if (-not $py) {
        throw "Python 3.10 or newer was not found. Install it from python.org (tick 'Add python.exe to PATH'), then run this again."
    }
    $pyExe = $py[0]
    $pyRest = @()
    if ($py.Length -gt 1) { $pyRest = $py[1..($py.Length - 1)] }
    Write-Host ("Using " + (& $pyExe @pyRest --version))

    New-Item -ItemType Directory -Force -Path $tmpDir | Out-Null
    $env:TEMP = $tmpDir
    $env:TMP = $tmpDir

    if (-not (Test-Path -LiteralPath $venvPy)) {
        Write-Host "Creating virtual environment in $venvDir"
        if (Test-Path -LiteralPath $venvDir) { Remove-Item -LiteralPath $venvDir -Recurse -Force }   # leftover of a failed run: no python in it
        $createdVenv = $true
        Invoke-Checked $pyExe ($pyRest + @('-m', 'venv', '.venv'))
    }

    $env:PIP_DISABLE_PIP_VERSION_CHECK = '1'
    $env:PIP_NO_CACHE_DIR = '1'   # also reaches the pip that pip starts to fetch the build tool
    $target = '.'
    if ($WithPsutil) { $target = '.[machine_guard]' }
    Write-Host "Installing the package (pip only; this is the only network use)"
    Invoke-Checked $venvPy @('-m', 'pip', 'install', '--no-cache-dir', '--quiet', '--editable', $target)
    $createdVenv = $false   # set up; a later failure (the demo) keeps the environment

    Write-Host "Running the demo (temporary files in $tmpDir, removed afterwards)"
    Invoke-Checked $venvPy @('-B', 'demo\run_demo.py')
}
catch {
    $failed = $true
    Write-Error $_.Exception.Message
}
finally {
    Pop-Location
    $env:TEMP = $oldTemp
    $env:TMP = $oldTmp
    $env:PIP_NO_CACHE_DIR = $oldNoCache
    $env:PIP_DISABLE_PIP_VERSION_CHECK = $oldNoVersionCheck
    if (Test-Path -LiteralPath $tmpDir) { Remove-Item -LiteralPath $tmpDir -Recurse -Force }
    if ($failed -and $createdVenv -and (Test-Path -LiteralPath $venvDir)) {
        Write-Host "Setup failed; removing the .venv this run created"
        Remove-Item -LiteralPath $venvDir -Recurse -Force
    }
}
if ($failed) { exit 1 }

Write-Host @"

Done. Next steps (run them from this folder; no activation step is needed, so the execution policy is not an issue):
  1. Read the last line above: "0 unexpected" means every refusal the demo expects did happen.
  2. See an approval gate end to end:   .\.venv\Scripts\python.exe examples\gateway_demo.py
  3. A worked example for a small accounting practice:   .\.venv\Scripts\python.exe examples\practice_desk_demo.py
  4. machine_guard (Windows PC protection): read docs\MACHINE_GUARD.md, then start with a --dry-run.
  5. Read THREAT_MODEL.md section 2 (what you must do for the guarantees to hold) before connecting a real mailbox.
To remove everything this script created: delete the .venv folder and any *.egg-info folder here.
"@
exit 0
