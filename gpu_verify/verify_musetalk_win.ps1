<#
.SYNOPSIS
Install and verify MuseTalk in an isolated project-local Python 3.10 environment.
.EXAMPLE
powershell -ExecutionPolicy Bypass -File gpu_verify\verify_musetalk_win.ps1
.NOTES
Requires git and an NVIDIA CUDA-capable driver on PATH.
Missing uv and ffmpeg are downloaded as verified portable releases under Root.
Does not install system software. Model/runtime caches stay under Root.
#>
param(
    [string]$Root = "",
    [string]$Ref = "",
    [string]$Deck = "",
    [string]$RepoDir = "",
    [string]$TorchVersion = "2.7.1",
    [string]$HfEndpoint = "https://huggingface.co",
    [string]$GitHubPrefix = "",
    [string]$MuseTalkCommit = "0a89dec45a0192b824e3cf4daf96c239440c5ed8",
    [double]$SmokeSeconds = 3,
    [switch]$SkipInstall,
    [switch]$SkipWeights,
    [switch]$SkipE2E
)
$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
if (-not $RepoDir) { $RepoDir = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path }
if (-not $Root) { $Root = Join-Path $RepoDir ".gpu-lab" }
$Root = [IO.Path]::GetFullPath($Root)
if ($Root -match '[^\x00-\x7F]|\s') { throw 'Root must be ASCII without spaces (upstream ffmpeg shell commands).' }
if ($SmokeSeconds -le 0) { throw 'SmokeSeconds must be positive.' }
$Report = Join-Path $Root "verify_report.md"
$NativeLog = Join-Path $Root "native_commands.log"
$Venv = Join-Path $Root "venv"
$Py = Join-Path $Venv "Scripts\python.exe"
$MuseTalk = Join-Path $Root "MuseTalk"
$OutDir = Join-Path $Root "out"
$WorkDir = Join-Path $Root "work"
New-Item -ItemType Directory -Force -Path $Root, $OutDir, $WorkDir | Out-Null
$env:UV_CACHE_DIR = Join-Path $Root "uv-cache"
$env:UV_PYTHON_INSTALL_DIR = Join-Path $Root "python"
$env:HF_HOME = Join-Path $Root "hf-cache"
$env:HF_ENDPOINT = $HfEndpoint
$env:TORCH_HOME = Join-Path $Root "torch-cache"
$env:TMP = $WorkDir
$env:TEMP = $WorkDir
$env:PYTHONUTF8 = "1"
$env:HF_HUB_DISABLE_SYMLINKS_WARNING = "1"
$env:HF_HUB_DOWNLOAD_TIMEOUT = "120"

function Log($message) {
    $line = "[{0}] {1}" -f (Get-Date -Format "HH:mm:ss"), $message
    Write-Host $line
    Add-Content -LiteralPath $Report -Value $line -Encoding UTF8
}
function Run($exe, [string[]]$argv, $cwd = $null) {
    Invoke-LoggedProcess -Executable $exe -ArgumentList $argv -WorkingDirectory $cwd -LogPath $NativeLog
}
function Step($name, [scriptblock]$body) {
    $timer = [Diagnostics.Stopwatch]::StartNew()
    try { & $body; Log ("PASS {0} ({1:N1}s)" -f $name, $timer.Elapsed.TotalSeconds) }
    catch { Log ("FAIL {0} ({1:N1}s): {2}" -f $name, $timer.Elapsed.TotalSeconds, $_.Exception.Message); throw }
}
function UvPip([string[]]$argv) { Run "uv" (@("pip", "install", "--python", $Py) + $argv) }
function Probe($path) {
    $result = & ffprobe -v error -show_entries format=duration -of default=nw=1:nk=1 $path
    if ($LASTEXITCODE -ne 0) { throw "ffprobe failed: $path" }
    return [double]::Parse(($result | Out-String).Trim(), [Globalization.CultureInfo]::InvariantCulture)
}
function PortableTool($repository, $assetName, $executable) {
    $toolRoot = Join-Path $Root "tools"
    $installed = Get-ChildItem -LiteralPath $toolRoot -Filter $executable -File -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($installed) { $env:Path = "$($installed.DirectoryName);$env:Path"; return }
    $release = Invoke-RestMethod "https://api.github.com/repos/$repository/releases/latest"
    $asset = $release.assets | Where-Object { $_.name -eq $assetName } | Select-Object -First 1
    if (-not $asset -or $asset.digest -notmatch '^sha256:([0-9a-f]{64})$') {
        throw "Release has no SHA256-verified asset $assetName; refusing to execute an unverified download."
    }
    $expected = $Matches[1]
    New-Item -ItemType Directory -Force -Path $toolRoot | Out-Null
    $zip = Join-Path $toolRoot $assetName
    if (-not (Test-Path -LiteralPath $zip) -or (Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash.ToLower() -ne $expected) {
        Invoke-WebRequest -UseBasicParsing ($GitHubPrefix + $asset.browser_download_url) -OutFile $zip
    }
    if ((Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash.ToLower() -ne $expected) { throw "SHA256 mismatch: $zip" }
    $destination = Join-Path $toolRoot ([IO.Path]::GetFileNameWithoutExtension($assetName))
    Expand-Archive -LiteralPath $zip -DestinationPath $destination -Force
    $installed = Get-ChildItem -LiteralPath $destination -Filter $executable -File -Recurse | Select-Object -First 1
    if (-not $installed) { throw "Downloaded archive contains no $executable" }
    $env:Path = "$($installed.DirectoryName);$env:Path"
    Log "Portable $executable source=$($asset.browser_download_url) sha256=$expected"
}

$failed = $false
. (Join-Path $PSScriptRoot "native_process.ps1")
$transcript = Join-Path $Root "verify_console.log"
Start-Transcript -Path $transcript -Append | Out-Null
try {
    Add-Content -LiteralPath $Report -Encoding UTF8 -Value "`n# MuseTalk verification $(Get-Date -Format o)`n"
    Log "Root=$Root; RepoDir=$RepoDir; Torch=$TorchVersion; PowerShell=$($PSVersionTable.PSVersion)"
    if (-not $SkipInstall) {
        Step "portable uv / FFmpeg when absent" {
            if (-not (Get-Command uv -ErrorAction SilentlyContinue)) { PortableTool "astral-sh/uv" "uv-x86_64-pc-windows-msvc.zip" "uv.exe" }
            if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue) -or -not (Get-Command ffprobe -ErrorAction SilentlyContinue)) {
                PortableTool "BtbN/FFmpeg-Builds" "ffmpeg-master-latest-win64-gpl-shared.zip" "ffmpeg.exe"
            }
        }
    } else {
        $localTools = Join-Path $Root "tools"
        if (Test-Path -LiteralPath $localTools) {
            Get-ChildItem -LiteralPath $localTools -File -Recurse | Where-Object { $_.Name -in @("uv.exe", "ffmpeg.exe") } | ForEach-Object { $env:Path = "$($_.DirectoryName);$env:Path" }
        }
    }
    Step "prerequisites" {
        foreach ($tool in @("git", "uv", "ffmpeg", "ffprobe", "nvidia-smi")) {
            if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) { throw "Missing executable on PATH: $tool" }
        }
        Run "nvidia-smi" @("--query-gpu=name,memory.total,driver_version", "--format=csv,noheader")
        $free = (New-Object IO.DriveInfo([IO.Path]::GetPathRoot($Root))).AvailableFreeSpace
        if ($free -lt 25GB) { throw 'At least 25 GB free space is required.' }
        foreach ($file in @("avatar_pip.py", "drivers\musetalk_driver.py", "gpu_verify\make_smoke_build.py")) {
            if (-not (Test-Path -LiteralPath (Join-Path $RepoDir $file))) { throw "Missing repository file: $file" }
        }
    }
    $FfmpegDir = Split-Path (Get-Command ffmpeg).Source
    if (-not $SkipInstall) {
        Step "Python 3.10 isolated venv" {
            if (-not (Test-Path -LiteralPath $Py)) { Run "uv" @("venv", $Venv, "--python", "3.10", "--seed") }
            Run $Py @("-c", "import sys; assert sys.version_info[:2] == (3,10); print(sys.version)")
        }
        Step "PyTorch cu128" {
            if ($TorchVersion -ne "2.7.1") { throw 'This tested installer pins torch 2.7.1 / torchvision 0.22.1 / torchaudio 2.7.1.' }
            UvPip @("torch==2.7.1", "torchvision==0.22.1", "torchaudio==2.7.1", "--index-url", "https://download.pytorch.org/whl/cu128")
            Run $Py @("-c", "import torch; assert torch.cuda.is_available(); x=torch.ones(2,device='cuda'); print(torch.__version__,torch.cuda.get_device_name(0),torch.cuda.get_device_capability(0),x.sum().item())")
        }
        Step "MuseTalk official source" {
            if (-not (Test-Path -LiteralPath (Join-Path $MuseTalk "scripts\inference.py"))) {
                Run "git" @("clone", "--depth", "1", "${GitHubPrefix}https://github.com/TMElyralab/MuseTalk.git", $MuseTalk)
            }
            $head = (& git -C $MuseTalk rev-parse HEAD | Out-String).Trim()
            if ($head -ne $MuseTalkCommit) { throw "MuseTalk commit $head differs from tested $MuseTalkCommit; use an isolated checkout or pass the reviewed commit." }
            Log "MuseTalk commit: $head"
        }
        Step "inference dependencies" {
            UvPip @("-r", (Join-Path $PSScriptRoot "requirements-gpu.txt"))
        }
        Step "MMCV Windows CUDA extension" {
            UvPip @("mmcv==2.2.0+a8073c7pt2.7.1cu128", "--find-links", "https://miropsota.github.io/torch_packages_builder/mmcv/")
            Run $Py @("-c", "import torch,mmcv; from mmcv.ops import roi_align; x=torch.rand(1,1,8,8,device='cuda'); roi=torch.tensor([[0,1,1,6,6]],dtype=torch.float,device='cuda'); y=roi_align(x,roi,(2,2)); assert tuple(y.shape)==(1,1,2,2); print(mmcv.__version__,'CUDA RoIAlign OK')")
        }
        Step "MMPose" {
            UvPip @("chumpy", "--no-build-isolation")
            UvPip @("mmpose==1.3.2", "mmdet==3.3.0", "--no-build-isolation")
            Run $Py @((Join-Path $PSScriptRoot "patch_mmdet_compat.py"))
            Run $Py @("-c", "import mmpose; from mmpose.apis import init_model,inference_topdown; print(mmpose.__version__)")
        }
    }
    if (-not $SkipWeights) {
        Step "official model downloads" {
            Run $Py @((Join-Path $PSScriptRoot "download_weights.py"), "--models", (Join-Path $MuseTalk "models"), "--torch-home", $env:TORCH_HOME)
        }
    }
    if (-not $Ref) { $Ref = Join-Path $MuseTalk "data\video\yongen.mp4" }
    $DemoAudio = Join-Path $OutDir "demo_audio.wav"
    Step "short official sample audio" {
        Run "ffmpeg" @("-y", "-v", "error", "-i", (Join-Path $MuseTalk "data\audio\yongen.wav"), "-t", "$SmokeSeconds", "-ar", "24000", "-ac", "1", $DemoAudio)
    }
    $Driver = Join-Path $RepoDir "drivers\musetalk_driver.py"
    Step "real MuseTalk GPU inference" {
        $demo = Join-Path $OutDir "demo_musetalk.mp4"
        Run $Py @($Driver, "--audio", $DemoAudio, "--ref", $Ref, "--out", $demo, "--repo", $MuseTalk,
                  "--work-dir", $WorkDir, "--ffmpeg-path", $FfmpegDir, "--use-float16")
        $actual = Probe $demo
        if ([math]::Abs($actual - (Probe $DemoAudio)) -gt 0.3) { throw "Inference duration mismatch: $actual" }
        Log "GPU result: $demo; duration=$actual"
    }
    $DriverCmdFile = Join-Path $Root "driver_cmd.txt"
    $DriverCmd = "`"$Py`" `"$Driver`" --audio {audio} --ref {ref} --out {out} --repo `"$MuseTalk`" --work-dir `"$WorkDir`" --ffmpeg-path `"$FfmpegDir`" --use-float16"
    Set-Content -LiteralPath $DriverCmdFile -Value $DriverCmd -Encoding UTF8
    if (-not $SkipE2E) {
        Step "avatar_pip end-to-end" {
            if ($Deck) {
                $deckPath = (Resolve-Path -LiteralPath $Deck).Path
                $build = Join-Path (Split-Path $deckPath) ([IO.Path]::GetFileNameWithoutExtension($deckPath) + "_build")
            } else {
                $smoke = Join-Path $OutDir "smoke"
                Run $Py @((Join-Path $PSScriptRoot "make_smoke_build.py"), "--audio", $DemoAudio, "--out", $smoke, "--seconds", "$SmokeSeconds")
                $deckPath = Join-Path $smoke "smoke.mp4"
                $build = Join-Path $smoke "smoke_build"
            }
            $final = Join-Path $OutDir "final_avatar.mp4"
            Run $Py @((Join-Path $RepoDir "avatar_pip.py"), $deckPath, "--build", $build, "--driver", "cmd", "--ref", $Ref,
                      "--driver-cwd", $MuseTalk, "--driver-cmd", "@$DriverCmdFile", "--shape", "circle", "--size", "0.22", "-o", $final)
            if ([math]::Abs((Probe $final) - (Probe $deckPath)) -gt 0.3) { throw 'Avatar composition duration mismatch.' }
            Log "Final video: $final"
        }
    }
    Step "version inventory" {
        Run $Py @("-c", "import torch,mmcv,mmpose,diffusers,transformers; print('torch',torch.__version__,'mmcv',mmcv.__version__,'mmpose',mmpose.__version__,'diffusers',diffusers.__version__,'transformers',transformers.__version__)")
    }
    Log "Verification completed. SkipE2E=$SkipE2E; command template: $DriverCmdFile"
} catch {
    $failed = $true
    Log "Verification stopped: $($_.Exception.Message). Native output: $NativeLog; transcript: $transcript"
} finally {
    Stop-Transcript | Out-Null
    $archive = Join-Path $PSScriptRoot "reports"
    New-Item -ItemType Directory -Force -Path $archive | Out-Null
    Copy-Item -LiteralPath $Report -Destination (Join-Path $archive "latest_musetalk.md") -Force
    Copy-Item -LiteralPath $transcript -Destination (Join-Path $archive "latest_musetalk.log") -Force
    if (Test-Path -LiteralPath $NativeLog) { Copy-Item -LiteralPath $NativeLog -Destination (Join-Path $archive "latest_native_commands.log") -Force }
}
if ($failed) { exit 1 }
