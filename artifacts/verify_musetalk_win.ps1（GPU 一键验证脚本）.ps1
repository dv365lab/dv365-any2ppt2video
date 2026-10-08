<#
.SYNOPSIS
  在 Windows + NVIDIA GPU 上搭建 MuseTalk，并验证 drivers\musetalk_driver.py 与 avatar_pip.py 的接线。

.DESCRIPTION
  面向 RTX 50 系（Blackwell, sm_120）调整过的安装路线（官方 README 的 torch 2.0.1/cu118 不支持 50 系）：
    uv 装 Python 3.10 → torch cu128 → MuseTalk 源码 → 预编译 mmcv 2.2.0（MiroPsota 轮子）+ mmpose 1.3.2
    → ffmpeg → 权重（hf-mirror）→ 官方示例音频经 musetalk_driver.py 推理 → avatar_pip.py 端到端
  每一步的结果追加到 <Root>\verify_report.md；失败即停并写明原因；重跑会跳过已完成的下载/克隆。
  在普通 PowerShell 窗口（5.1 或 7 均可）运行，需要能访问 GitHub / PyPI / hf-mirror。

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File gpu_verify\verify_musetalk_win.ps1 -Root F:\Projects\MuseTalk-lab
  powershell -ExecutionPolicy Bypass -File gpu_verify\verify_musetalk_win.ps1 -Root F:\Projects\MuseTalk-lab -Ref F:\me.mp4 -Deck F:\videos\deck.mp4

.PARAMETER Root         安装根目录（会创建 venv\ MuseTalk\ ffmpeg\ out\），放在空间充足的盘。
.PARAMETER Ref          参考视频或照片；缺省用 MuseTalk 自带 data\video\yongen.mp4。
.PARAMETER Deck         可选：ppt2video 出的 mp4（旁边要有 <deck>_build\），用于最后的真实端到端；不给就用示例音频拼一页。
.PARAMETER RepoDir      本仓库目录（含 avatar_pip.py、drivers\），缺省为脚本所在目录的上一级。
.PARAMETER TorchVersion torch 版本，必须有对应的 mmcv 轮子：2.7.0 / 2.7.1 / 2.8.0 / 2.9.0 / 2.9.1。
.PARAMETER HfEndpoint   HuggingFace 镜像，默认 https://hf-mirror.com。
.PARAMETER GitHubPrefix 可选 GitHub 加速前缀（如 https://gh-proxy.com/ ），拼在 https://github.com/... 前面。
#>
param(
    [string]$Root = "F:\Projects\MuseTalk-lab",
    [string]$Ref = "",
    [string]$Deck = "",
    [string]$RepoDir = "",
    [string]$TorchVersion = "2.7.1",
    [string]$HfEndpoint = "https://hf-mirror.com",
    [string]$GitHubPrefix = "",
    [switch]$SkipInstall,
    [switch]$SkipWeights,
    [switch]$SkipE2E
)

$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
if (-not $RepoDir) { $RepoDir = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path }
$Report = Join-Path $Root "verify_report.md"
$Venv = Join-Path $Root "venv"
$Py = Join-Path $Venv "Scripts\python.exe"
$MuseTalk = Join-Path $Root "MuseTalk"
$FfmpegDir = Join-Path $Root "ffmpeg"
$OutDir = Join-Path $Root "out"
New-Item -ItemType Directory -Force -Path $Root, $OutDir | Out-Null

function Log($msg) {
    $line = "[{0}] {1}" -f (Get-Date -Format "HH:mm:ss"), $msg
    Write-Host $line
    Add-Content -Path $Report -Value $line -Encoding UTF8
}
function Section($title) {
    Add-Content -Path $Report -Value "`n## $title`n" -Encoding UTF8
    Write-Host "`n== $title ==" -ForegroundColor Cyan
}
function Step($name, [scriptblock]$body) {
    $sw = [Diagnostics.Stopwatch]::StartNew()
    try {
        & $body
        Log ("PASS  {0}  ({1:N0}s)" -f $name, $sw.Elapsed.TotalSeconds)
    } catch {
        Log ("FAIL  {0}  ({1:N0}s): {2}" -f $name, $sw.Elapsed.TotalSeconds, $_.Exception.Message)
        Log "报告在 $Report ，连同终端里最后几十行报错一起发回来即可继续排错。"
        exit 1
    }
}
# 调用外部程序：参数以数组传入，由 PowerShell 处理带空格的路径；非零退出码抛异常
function Run($exe, [string[]]$argv, $cwd = $null) {
    if ($cwd) { Push-Location $cwd }
    try {
        & $exe @argv
        if ($LASTEXITCODE -ne 0) { throw "$exe 退出码 $LASTEXITCODE" }
    } finally {
        if ($cwd) { Pop-Location }
    }
}
function UvPip([string[]]$argv) { Run "uv" (@("pip", "install", "--python", $Py) + $argv) }
function Probe($path) { (& ffprobe -v error -show_entries format=duration -of default=nw=1:nk=1 $path | Out-String).Trim() }

Add-Content -Path $Report -Value "`n# MuseTalk 接线验证报告  $(Get-Date -Format 'yyyy-MM-dd HH:mm')`n" -Encoding UTF8
Log "Root=$Root  RepoDir=$RepoDir  torch=$TorchVersion  PS=$($PSVersionTable.PSVersion)"

Section "0. 环境检查"
Step "nvidia-smi" {
    $gpu = (& nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader | Out-String).Trim()
    Log "GPU: $gpu"
    $drv = [double](($gpu -split ",")[2].Trim())
    if ($drv -lt 570) { throw "驱动 $drv 过旧，CUDA 12.8 运行时需要 >= 570" }
}
Step "git" { Log ("git: " + (& git --version)) }
Step "磁盘空间" {
    $drive = New-Object IO.DriveInfo((Split-Path $Root -Qualifier) + "\")
    $free = [math]::Round($drive.AvailableFreeSpace / 1GB)
    Log "剩余 $free GB"
    if ($free -lt 25) { throw "至少需要 25 GB（torch 约 3 GB，权重约 5 GB，再加缓存）" }
}
Step "仓库文件" {
    foreach ($f in @("avatar_pip.py", "drivers\musetalk_driver.py", "gpu_verify\make_smoke_build.py")) {
        if (-not (Test-Path (Join-Path $RepoDir $f))) { throw "RepoDir 下找不到 $f（RepoDir=$RepoDir）" }
    }
}

if (-not $SkipInstall) {
    Section "1. Python 环境"
    Step "uv" {
        if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
            Invoke-Expression (Invoke-RestMethod https://astral.sh/uv/install.ps1)
            $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
        }
        Log ("uv: " + (& uv --version))
    }
    Step "venv (Python 3.10, 带 pip)" {
        if (-not (Test-Path $Py)) { Run "uv" @("venv", $Venv, "--python", "3.10", "--seed") }
        Log ("python: " + (& $Py --version))
    }
    Step "torch $TorchVersion cu128" {
        UvPip @("torch==$TorchVersion", "torchvision", "torchaudio", "--index-url", "https://download.pytorch.org/whl/cu128")
        $chk = (& $Py -c "import torch; print(torch.__version__, torch.cuda.is_available(), torch.cuda.get_device_name(0), torch.cuda.get_device_capability(0))" | Out-String).Trim()
        Log "torch: $chk"
        if ($chk -notmatch "True") { throw "torch.cuda.is_available() 为 False" }
    }

    Section "2. MuseTalk 源码与依赖"
    Step "clone MuseTalk" {
        if (-not (Test-Path (Join-Path $MuseTalk "scripts\inference.py"))) {
            Run "git" @("clone", "--depth", "1", "${GitHubPrefix}https://github.com/TMElyralab/MuseTalk.git", $MuseTalk)
        }
        Log ("commit: " + (& git -C $MuseTalk rev-parse --short HEAD))
    }
    Step "requirements（去掉 tensorflow / tensorboard / gradio）" {
        $req = Get-Content (Join-Path $MuseTalk "requirements.txt") | Where-Object { $_ -and ($_ -notmatch '^(tensorflow|tensorboard|gradio)') }
        $filtered = Join-Path $Root "requirements.filtered.txt"
        $req | Set-Content $filtered -Encoding ASCII
        UvPip @("-r", $filtered)
    }
    Step "mmengine + 预编译 mmcv 2.2.0" {
        UvPip @("mmengine==0.10.7", "setuptools<81", "wheel", "cython")
        UvPip @("mmcv==2.2.0+a8073c7pt${TorchVersion}cu128", "--find-links", "https://miropsota.github.io/torch_packages_builder/mmcv/")
        $chk = (& $Py -c "import mmcv; from mmcv.ops import RoIAlign; print(mmcv.__version__, 'ops ok')" | Out-String).Trim()
        Log "mmcv: $chk"
    }
    Step "mmpose 1.3.2" {
        # chumpy 只有 sdist 且 setup.py 要 import pip，所以关掉 build isolation（venv 已带 pip）；
        # xtcocotools 有 cp310 的 Windows 轮子，无需编译。
        UvPip @("chumpy", "--no-build-isolation")
        UvPip @("mmpose==1.3.2", "--no-build-isolation")
        $chk = (& $Py -c "import mmpose; from mmpose.apis import init_model, inference_topdown; print(mmpose.__version__)" | Out-String).Trim()
        Log "mmpose: $chk"
    }
    Step "ffmpeg" {
        $exe = Join-Path $FfmpegDir "bin\ffmpeg.exe"
        if (-not (Test-Path $exe)) {
            $zip = Join-Path $Root "ffmpeg.zip"
            Invoke-WebRequest "${GitHubPrefix}https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl-shared.zip" -OutFile $zip
            Expand-Archive $zip -DestinationPath $Root -Force
            $extracted = Get-ChildItem $Root -Directory | Where-Object { $_.Name -like "ffmpeg-master-latest*" } | Select-Object -First 1
            Move-Item $extracted.FullName $FfmpegDir
            Remove-Item $zip
        }
        $env:Path = "$FfmpegDir\bin;$env:Path"
        Log ("ffmpeg: " + ((& ffmpeg -version | Select-Object -First 1)))
    }
}
$env:Path = "$FfmpegDir\bin;$env:Path"

if (-not $SkipWeights) {
    Section "3. 权重"
    Step "下载权重（$HfEndpoint）" {
        $env:HF_ENDPOINT = $HfEndpoint
        $models = Join-Path $MuseTalk "models"
        $cli = Join-Path $Venv "Scripts\huggingface-cli.exe"
        $dl = @(
            @("TMElyralab/MuseTalk", $models, @()),
            @("stabilityai/sd-vae-ft-mse", (Join-Path $models "sd-vae"), @("config.json", "diffusion_pytorch_model.bin")),
            @("openai/whisper-tiny", (Join-Path $models "whisper"), @("config.json", "pytorch_model.bin", "preprocessor_config.json")),
            @("yzd-v/DWPose", (Join-Path $models "dwpose"), @("dw-ll_ucoco_384.pth")),
            @("ByteDance/LatentSync", (Join-Path $models "syncnet"), @("latentsync_syncnet.pt")),
            @("ManyOtherFunctions/face-parse-bisent", (Join-Path $models "face-parse-bisent"), @("79999_iter.pth", "resnet18-5c106cde.pth"))
        )
        foreach ($d in $dl) {
            $argv = @("download", $d[0], "--local-dir", $d[1])
            if ($d[2].Count -gt 0) { $argv += "--include"; $argv += $d[2] }
            Run $cli $argv
        }
        foreach ($f in @("musetalkV15\unet.pth", "musetalkV15\musetalk.json", "sd-vae\diffusion_pytorch_model.bin",
                         "whisper\pytorch_model.bin", "dwpose\dw-ll_ucoco_384.pth",
                         "face-parse-bisent\79999_iter.pth", "face-parse-bisent\resnet18-5c106cde.pth")) {
            if (-not (Test-Path (Join-Path $models $f))) { throw "缺少权重 $f" }
        }
        Log "权重齐全"
    }
    Step "s3fd 人脸检测权重（首次运行会从 adrianbulat.com 下载，先预取）" {
        $ckpt = Join-Path $env:USERPROFILE ".cache\torch\hub\checkpoints\s3fd-619a316812.pth"
        if (-not (Test-Path $ckpt)) {
            New-Item -ItemType Directory -Force -Path (Split-Path $ckpt) | Out-Null
            try {
                Invoke-WebRequest "https://www.adrianbulat.com/downloads/python-fan/s3fd-619a316812.pth" -OutFile $ckpt
            } catch {
                Log "预取失败（$($_.Exception.Message)），推理时会由 torch 自行下载；若也失败，请手动下载到 $ckpt"
                if (Test-Path $ckpt) { Remove-Item $ckpt }
            }
        }
        if (Test-Path $ckpt) { Log "s3fd: $ckpt" }
    }
}

Section "4. 官方示例音频 → musetalk_driver.py"
if (-not $Ref) { $Ref = Join-Path $MuseTalk "data\video\yongen.mp4" }
$Driver = Join-Path $RepoDir "drivers\musetalk_driver.py"
$DemoAudio = Join-Path $MuseTalk "data\audio\yongen.wav"
Step "musetalk_driver.py 单页推理" {
    $out = Join-Path $OutDir "demo_musetalk.mp4"
    Run $Py @($Driver, "--audio", $DemoAudio, "--ref", $Ref, "--out", $out, "--ffmpeg-path", "$FfmpegDir\bin", "--use-float16") $MuseTalk
    Log ("输出 {0}  时长 {1}s（音频 {2}s）" -f $out, (Probe $out), (Probe $DemoAudio))
}

# avatar_pip 的 --driver-cmd 模板写进文件，用 @文件 传入，避免在 PowerShell 里转义嵌套引号
$DriverCmdFile = Join-Path $Root "driver_cmd.txt"
$DriverCmd = "`"$Py`" `"$Driver`" --audio {audio} --ref {ref} --out {out} --ffmpeg-path `"$FfmpegDir\bin`" --use-float16"
Set-Content -Path $DriverCmdFile -Value $DriverCmd -Encoding UTF8

if (-not $SkipE2E) {
    Section "5. avatar_pip.py 端到端"
    Step "avatar_pip --driver cmd" {
        if ($Deck) {
            $deckPath = (Resolve-Path $Deck).Path
            $build = Join-Path (Split-Path $deckPath) ([IO.Path]::GetFileNameWithoutExtension($deckPath) + "_build")
            if (-not (Test-Path (Join-Path $build "timeline.json"))) { throw "找不到 $build\timeline.json" }
        } else {
            $smoke = Join-Path $OutDir "smoke"
            Run $Py @((Join-Path $RepoDir "gpu_verify\make_smoke_build.py"), "--audio", $DemoAudio, "--out", $smoke)
            $deckPath = Join-Path $smoke "smoke.mp4"
            $build = Join-Path $smoke "smoke_build"
        }
        $final = Join-Path $OutDir "final_avatar.mp4"
        Run $Py @((Join-Path $RepoDir "avatar_pip.py"), $deckPath, "--build", $build, "--driver", "cmd", "--ref", $Ref,
                  "--driver-cwd", $MuseTalk, "--driver-cmd", "@$DriverCmdFile", "--shape", "circle", "--size", "0.22", "-o", $final) $RepoDir
        Log ("成片 {0}  时长 {1}s（主片 {2}s）" -f $final, (Probe $final), (Probe $deckPath))
    }
}

Section "6. 结论"
$ver = (& $Py -c "import torch, mmcv, mmpose, diffusers, transformers; print('torch', torch.__version__, '| mmcv', mmcv.__version__, '| mmpose', mmpose.__version__, '| diffusers', diffusers.__version__, '| transformers', transformers.__version__)" | Out-String).Trim()
Log $ver
Log "以后给 avatar_pip.py 用：--driver cmd --driver-cwd `"$MuseTalk`" --driver-cmd @$DriverCmdFile --ref <你的参考视频>"
Log "全部通过。"
