# Prepares a new Windows PC for the MiniDAQ GUI, then runs install_windows.ps1.
#
#   Double-click setup_new_pc.bat, or in PowerShell:
#   powershell -ExecutionPolicy Bypass -File .\setup_new_pc.ps1 [-CheckOnly] [-Yes] [-SkipTests]
#
# Checks, and offers to install what is missing:
#   1. 64-bit Windows and an internet connection
#   2. Python 3.11 with the py launcher        (the compiled modules are built for Python 3.11)
#   3. Microsoft Visual C++ runtime, x64       (needed by the compiled modules)
#   4. Npcap                                   (packet capture; its free installer is interactive)
#   5. A .venv copied from another PC          (it cannot work here, so it is renamed and rebuilt)
# Then install_windows.ps1 creates the Python environment and runs its self-tests.
#
# Every installer is downloaded from its publisher and run only if its digital signature is valid
# and names that publisher.  Installing the runtime and Npcap shows a Windows administrator prompt.
# Written for Windows PowerShell 5.1, which every Windows 10/11 PC has.

param(
    [switch]$CheckOnly,   # Report only; download and install nothing.
    [switch]$Yes,         # Do not ask before installing what is missing.
    [switch]$SkipTests    # Passed on to install_windows.ps1.
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"   # Windows PowerShell downloads crawl with a progress bar.
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$Root = $PSScriptRoot
$PythonVersion = "3.11"
$Downloads = @{
    Python = @{ Url = "https://www.python.org/ftp/python/3.11.9/python-3.11.9-amd64.exe"; Signer = "Python Software Foundation" }
    VcRedist = @{ Url = "https://aka.ms/vs/17/release/vc_redist.x64.exe"; Signer = "Microsoft Corporation" }
    Npcap = @{ Url = "https://npcap.com/dist/npcap-1.90.exe"; Signer = "Nmap Software LLC" }
}
# The compiled modules were built with Visual Studio 2022 (runtime 14.4x); older runtimes can crash them.
$MinVcRuntime = [version]"14.40"

function Write-Status($name, $ok, $detail) {
    $mark = if ($ok) { "OK     " } else { "MISSING" }
    $colour = if ($ok) { "Green" } else { "Yellow" }
    Write-Host ("  [{0}] {1,-22} {2}" -f $mark, $name, $detail) -ForegroundColor $colour
}

# ---------------------------------------------------------------------------------------- checks
function Find-PyLauncher {
    $command = Get-Command py -ErrorAction SilentlyContinue
    if ($command) { return $command.Source }
    foreach ($path in @("$env:LOCALAPPDATA\Programs\Python\Launcher\py.exe", "$env:SystemRoot\py.exe")) {
        if (Test-Path $path) { return $path }
    }
    return $null
}

function Get-PythonStatus {
    # Windows PowerShell 5.1 turns a native program's error text into a fatal error under "Stop".
    $ErrorActionPreference = "Continue"
    $launcher = Find-PyLauncher
    if (-not $launcher) { return @{ Ok = $false; Detail = "no py launcher, so no usable Python $PythonVersion" } }
    try {
        $version = & $launcher "-$PythonVersion" -c "import sys; print(sys.version.split()[0])" 2>$null
    } catch {
        $version = $null
    }
    if ($LASTEXITCODE -ne 0 -or -not $version) { return @{ Ok = $false; Detail = "py launcher found, but no Python $PythonVersion" } }
    return @{ Ok = $true; Detail = "Python $version"; Launcher = $launcher }
}

function Get-VcRuntimeStatus {
    $key = Get-ItemProperty "HKLM:\SOFTWARE\Microsoft\VisualStudio\14.0\VC\Runtimes\x64" -ErrorAction SilentlyContinue
    if (-not $key -or $key.Installed -ne 1) { return @{ Ok = $false; Detail = "not installed" } }
    $version = [version]($key.Version.TrimStart("v"))
    if ($version -lt $MinVcRuntime) { return @{ Ok = $false; Detail = "$version is older than $MinVcRuntime" } }
    return @{ Ok = $true; Detail = "$version" }
}

function Get-NpcapStatus {
    $native = Join-Path $env:SystemRoot "System32\Npcap\wpcap.dll"
    $compat = Join-Path $env:SystemRoot "System32\wpcap.dll"
    $tool = Join-Path $env:ProgramFiles "Npcap\NPFInstall.exe"
    $version = if (Test-Path $tool) { "Npcap $((Get-Item $tool).VersionInfo.ProductVersion)" } else { "Npcap" }
    if (Test-Path $native) { return @{ Ok = $true; Detail = $version } }
    if (Test-Path $compat) {
        $product = (Get-Item $compat).VersionInfo.ProductName
        return @{ Ok = $true; Detail = "$product (WinPcap is unmaintained; Npcap is recommended)" }
    }
    return @{ Ok = $false; Detail = "no packet driver" }
}

function Get-VenvStatus {
    # A .venv records the Python it was made from; one copied from another PC points somewhere else.
    $ErrorActionPreference = "Continue"   # See Get-PythonStatus.
    $venv = Join-Path $Root ".venv"
    $python = Join-Path $venv "Scripts\python.exe"
    if (-not (Test-Path $venv)) { return @{ Ok = $true; Detail = "none yet (install_windows.ps1 creates it)" } }
    if (Test-Path $python) {
        try {
            & $python -c "import sys" 2>$null
            if ($LASTEXITCODE -eq 0) { return @{ Ok = $true; Detail = "works" } }
        } catch {
            # A damaged python.exe cannot even be started.
        }
    }
    return @{ Ok = $false; Detail = "does not run on this PC (copied from another one?)"; Path = $venv }
}

function Find-Vivado {
    $command = Get-Command vivado, vivado_lab -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($command) { return $command.Source }
    foreach ($drive in (Get-PSDrive -PSProvider FileSystem).Root) {
        foreach ($pattern in @("Xilinx\Vivado\*\bin\vivado.bat", "Xilinx\Vivado_Lab\*\bin\vivado_lab.bat",
                               "AMDDesignTools\*\Vivado\bin\vivado.bat")) {
            $found = Get-ChildItem -Path (Join-Path $drive $pattern) -ErrorAction SilentlyContinue | Select-Object -First 1
            if ($found) { return $found.FullName }
        }
    }
    return $null
}

function Test-Internet {
    try {
        Invoke-WebRequest -Uri "https://pypi.org/simple/pip/" -Method Head -UseBasicParsing -TimeoutSec 15 | Out-Null
        return $true
    } catch {
        return $false
    }
}

# ------------------------------------------------------------------------------------- installers
function Get-SignedInstaller($name) {
    $item = $Downloads[$name]
    $folder = Join-Path $env:TEMP "minidaq_setup"
    New-Item -ItemType Directory -Force -Path $folder | Out-Null
    $file = Join-Path $folder ([IO.Path]::GetFileName(([uri]$item.Url).AbsolutePath))
    Write-Host "  Downloading $($item.Url) ..."
    Invoke-WebRequest -Uri $item.Url -OutFile $file -UseBasicParsing
    Assert-Signed $file $item.Signer
    return $file
}

function Assert-Signed($file, $signer) {
    $signature = Get-AuthenticodeSignature $file
    $subject = if ($signature.SignerCertificate) { $signature.SignerCertificate.Subject } else { "" }
    if ($signature.Status -ne "Valid" -or $subject -notmatch "CN=$([regex]::Escape($signer))") {
        Remove-Item $file -Force -ErrorAction SilentlyContinue
        throw "$file is not validly signed by $signer (status $($signature.Status), signer '$subject'); not run."
    }
    Write-Host "  Signature valid: $signer"
}

function Install-Python {
    $installer = Get-SignedInstaller "Python"
    Write-Host "  Installing Python for this user (no administrator rights needed) ..."
    $arguments = "/quiet InstallAllUsers=0 Include_launcher=1 InstallLauncherAllUsers=0 PrependPath=0 Include_test=0"
    $process = Start-Process -FilePath $installer -ArgumentList $arguments -Wait -PassThru
    Remove-Item $installer -Force -ErrorAction SilentlyContinue
    if ($process.ExitCode -ne 0) { throw "The Python installer failed (exit code $($process.ExitCode))." }
    # The launcher's folder is added to PATH for new windows only; this one needs it now.
    $launcherDir = "$env:LOCALAPPDATA\Programs\Python\Launcher"
    if (Test-Path $launcherDir) { $env:PATH = "$launcherDir;$env:PATH" }
}

function Install-VcRuntime {
    $installer = Get-SignedInstaller "VcRedist"
    Write-Host "  Installing the Visual C++ runtime (accept the administrator prompt) ..."
    $process = Start-Process -FilePath $installer -ArgumentList "/install /quiet /norestart" -Verb RunAs -Wait -PassThru
    Remove-Item $installer -Force -ErrorAction SilentlyContinue
    # 3010: installed, restart pending.  1638: a newer version is already there.
    if (@(0, 3010, 1638) -notcontains $process.ExitCode) {
        throw "The Visual C++ runtime installer failed (exit code $($process.ExitCode))."
    }
    if ($process.ExitCode -eq 3010) { Write-Warning "Restart Windows when setup has finished." }
}

function Install-Npcap {
    $installer = Get-SignedInstaller "Npcap"
    Write-Host ""
    Write-Host "  The free Npcap installer cannot run unattended, so its window opens now." -ForegroundColor Cyan
    Write-Host "  Accept the administrator prompt and keep the default options." -ForegroundColor Cyan
    Write-Host "  Leave 'Restrict Npcap driver's access to Administrators only' unticked," -ForegroundColor Cyan
    Write-Host "  or the GUI will have to be started as administrator." -ForegroundColor Cyan
    Start-Process -FilePath $installer -Verb RunAs -Wait | Out-Null
    Remove-Item $installer -Force -ErrorAction SilentlyContinue
    if (-not (Get-NpcapStatus).Ok) { throw "Npcap is still not installed." }
}

function Move-BrokenVenv($path) {
    # Kept, not deleted, in case it holds anything wanted; delete it by hand when setup works.
    $target = "$path.broken-$(Get-Date -Format yyyyMMdd-HHmmss)"
    Rename-Item -Path $path -NewName (Split-Path $target -Leaf)
    Write-Host "  Renamed the old environment to $(Split-Path $target -Leaf)"
}

# ------------------------------------------------------------------------------------------- main
function Invoke-Setup {
    Write-Host ""
    Write-Host "MiniDAQ GUI: checking this PC" -ForegroundColor Cyan
    if (-not [Environment]::Is64BitOperatingSystem) { throw "64-bit Windows is required." }

    $online = Test-Internet
    Write-Status "Internet (pypi.org)" $online $(if ($online) { "reachable" } else { "needed to download Python packages" })
    $checks = [ordered]@{
        "Python $PythonVersion" = @{ Status = Get-PythonStatus; Fix = { Install-Python } }
        "Visual C++ runtime" = @{ Status = Get-VcRuntimeStatus; Fix = { Install-VcRuntime } }
        "Npcap" = @{ Status = Get-NpcapStatus; Fix = { Install-Npcap } }
        "Python environment" = @{ Status = Get-VenvStatus; Fix = $null }
    }
    foreach ($name in $checks.Keys) { Write-Status $name $checks[$name].Status.Ok $checks[$name].Status.Detail }

    $vivado = Find-Vivado
    Write-Host ""
    if ($vivado) {
        Write-Host "  Vivado found ($vivado): tcl\program_kcu105.tcl can load the KCU105."
    } else {
        Write-Host "  Vivado not found. It is only needed to load the KCU105 bitstream; the free"
        Write-Host "  Vivado Lab Edition comes from AMD's download page (an AMD account is required)."
    }

    $missing = @($checks.Keys | Where-Object { -not $checks[$_].Status.Ok })
    if ($CheckOnly) {
        Write-Host ""
        if ($missing) { Write-Host "Missing: $($missing -join ', ')" } else { Write-Host "Everything needed is present." }
        return
    }
    if (-not $online) { throw "No internet connection: the Python packages cannot be installed." }

    if ($missing) {
        Write-Host ""
        if (-not $Yes) {
            $answer = Read-Host "Install or repair: $($missing -join ', ')? [Y/n]"
            if ($answer -and $answer -notmatch "^[Yy]") { Write-Host "Nothing changed."; return }
        }
        foreach ($name in $missing) {
            Write-Host ""
            Write-Host "$name" -ForegroundColor Cyan
            if ($name -eq "Python environment") { Move-BrokenVenv $checks[$name].Status.Path }
            else { & $checks[$name].Fix }
        }
        $python = Get-PythonStatus
        if (-not $python.Ok) { throw "Python $PythonVersion is still not usable: $($python.Detail)" }
    }

    Write-Host ""
    Write-Host "Setting up the Python environment (install_windows.ps1) ..." -ForegroundColor Cyan
    $installArgs = @{ Python = $PythonVersion }
    if ($SkipTests) { $installArgs.SkipTests = $true }
    & (Join-Path $Root "install_windows.ps1") @installArgs
}

if ($MyInvocation.InvocationName -ne ".") {
    try {
        Invoke-Setup
    } catch {
        Write-Host ""
        Write-Host "Setup stopped: $($_.Exception.Message)" -ForegroundColor Red
        exit 1
    }
}
