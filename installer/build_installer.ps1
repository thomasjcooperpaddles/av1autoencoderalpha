# =====================================================================
# build_installer.ps1 - compiles AV1PipelineSetup.exe
#
# Uses the C# compiler that ships inside Windows. There is no SDK to
# install, no NuGet restore and no build server: if the machine can run
# Windows it can build this.
#
# Run from anywhere:  powershell -ExecutionPolicy Bypass -File build_installer.ps1
# =====================================================================
$ErrorActionPreference = "Stop"

$here    = Split-Path -Parent $MyInvocation.MyCommand.Path
$sw      = Split-Path -Parent $here
$csc     = "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
$stage   = Join-Path $here "stage"
$outExe  = Join-Path $here "AV1PipelineSetup.exe"

function Say($m) { Write-Host ("  " + $m) }

Write-Host ""
Write-Host "AV1 Pipeline installer build"
Write-Host "============================"

if (-not (Test-Path $csc)) {
    throw "The in-box C# compiler is missing: $csc"
}
Say ("compiler : " + $csc)

# ---- the payload ----------------------------------------------------
# Names here become the manifest resource names the installer reads,
# so they must match PayloadFiles / ConfigResource in the .cs file.
$payload = @(
    "av1_pipeline_v0_1.py",
    "av1_pipeline_gui_v0_1.py",
    "av1_metadata.py",
    "av1_subs.py",
    "av1_warp.py",
    "av1_upscale_cuda.py",
    "av1_pipeline_config.txt",
    "av1_universe_order.json"
)

# Staging copies avoid quoting trouble: the source folder has spaces in
# its path and csc's /resource: switch takes a comma-separated pair.
if (Test-Path $stage) { Remove-Item $stage -Recurse -Force }
New-Item -ItemType Directory -Path $stage | Out-Null

$total = 0
foreach ($f in $payload) {
    $src = Join-Path $sw $f
    if (-not (Test-Path $src)) { throw "payload file missing: $src" }
    Copy-Item $src (Join-Path $stage $f) -Force
    $len = (Get-Item $src).Length
    $total += $len
    Say ("payload  : {0,-28} {1,9:N0} bytes" -f $f, $len)
}
Say ("total    : {0:N0} bytes" -f $total)

# ---- the TMDB key never ships ---------------------------------------
# The config in the source folder is the WORKING config, and it holds
# the owner's own TMDB API key. It was being embedded as it stood: the
# 0.256 installer carried that key in clear text. The staged copy has
# the value blanked here, and the build fails if a key is still there.
# Done in Python, on bytes, so nothing re-encodes the file.
$scrub = @'
import re, sys, pathlib
p = pathlib.Path(sys.argv[1])
b = p.read_bytes()
b2, n = re.subn(rb"(?m)^([ \t]*tmdb_api_key[ \t]*=)[ \t]*[^\r\n]*", rb"\1", b)
# the scratch folder is this machine's too: another one chooses its own
b2, ns = re.subn(rb"(?m)^([ \t]*sr_tmp_dir[ \t]*=)[ \t]*[^\r\n]*", rb"\1", b2)
p.write_bytes(b2)
left = re.search(rb"(?m)^[ \t]*(tmdb_api_key|sr_tmp_dir)[ \t]*=[ \t]*\S", b2)
print("blanked %d line(s), scratch path %d" % (n, ns))
sys.exit(1 if left else 0)
'@
$scrubPath = Join-Path $here "_scrub_key.py"
Set-Content -Path $scrubPath -Value $scrub -Encoding ascii
$scrubOut = & python $scrubPath (Join-Path $stage "av1_pipeline_config.txt")
$scrubRc = $LASTEXITCODE
Remove-Item $scrubPath -Force
if ($scrubRc -ne 0) { throw "the staged config still contains a TMDB key" }
Say ("api key  : $scrubOut in the staged config")

# ---- version consistency -------------------------------------------
# The installer displays a version and writes it into the stamp file.
# If it disagrees with the code it is shipping, the stamp lies - which
# is the exact fault the 0.001 build-number rule exists to prevent.
$verLine = Select-String -Path (Join-Path $sw "av1_pipeline_v0_1.py") `
                         -Pattern '^VERSION = "([0-9.]+)"' |
           Select-Object -First 1
if (-not $verLine) { throw "could not read VERSION from the pipeline" }
$pyVer = $verLine.Matches[0].Groups[1].Value

$csVerLine = Select-String -Path (Join-Path $here "AV1PipelineSetup.cs") `
                           -Pattern 'PipelineVersion = "([0-9.]+)"' |
             Select-Object -First 1
if (-not $csVerLine) { throw "could not read PipelineVersion from the .cs" }
$csVer = $csVerLine.Matches[0].Groups[1].Value

if ($pyVer -ne $csVer) {
    throw ("version mismatch: the pipeline is $pyVer but the installer " +
           "says $csVer. Update PipelineVersion in AV1PipelineSetup.cs.")
}
Say ("version  : $pyVer, matching the pipeline")

# ---- compile --------------------------------------------------------
$resArgs = @()
foreach ($f in $payload) {
    $resArgs += ("/resource:" + (Join-Path $stage $f) + ",payload." + $f)
}

$refs = @(
    "/r:System.dll",
    "/r:System.Drawing.dll",
    "/r:System.Windows.Forms.dll",
    "/r:System.IO.Compression.dll",
    "/r:System.IO.Compression.FileSystem.dll"
)

$args = @(
    "/nologo",
    "/target:winexe",
    "/platform:anycpu",
    "/optimize+",
    "/warn:3",
    ("/out:" + $outExe)
) + $refs + $resArgs + @((Join-Path $here "AV1PipelineSetup.cs"))

if (Test-Path $outExe) { Remove-Item $outExe -Force }

Write-Host ""
Say "compiling..."
& $csc $args
if ($LASTEXITCODE -ne 0) {
    throw "compilation failed with exit code $LASTEXITCODE"
}

Remove-Item $stage -Recurse -Force

$info = Get-Item $outExe
Write-Host ""
Say ("built    : " + $info.FullName)
Say ("size     : {0:N0} bytes ({1:N2} MB)" -f $info.Length, ($info.Length/1MB))
Write-Host ""
Write-Host "Done. AV1PipelineSetup.exe is self-contained: it carries the"
Write-Host "pipeline inside it and needs only .NET Framework 4.x, which is"
Write-Host "already on every Windows 10 and 11 machine."
Write-Host ""
