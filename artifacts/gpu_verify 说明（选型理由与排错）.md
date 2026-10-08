# gpu_verify —— 在真实 GPU 机器上验证 MuseTalk 接线

`drivers/musetalk_driver.py` 在仓库 CI 里只能用假的 `torch` / `scripts.inference` 验证参数拼装与文件搬运（见 `tests/`），
口型是否真的能出来，必须在有 NVIDIA 显卡、能联网的机器上跑一次。这个目录就是那一次验证的"一键脚本 + 报告模板"。

## 一条命令

在仓库目录打开 PowerShell（5.1 或 7 都行）：

```powershell
powershell -ExecutionPolicy Bypass -File gpu_verify\verify_musetalk_win.ps1 -Root F:\Projects\MuseTalk-lab
```

可选参数：

| 参数 | 说明 |
|---|---|
| `-Ref F:\me.mp4` | 你自己的参考视频/照片（纯色背景、5–10 秒、正脸）；缺省用 MuseTalk 自带 `data\video\yongen.mp4` |
| `-Deck F:\videos\deck.mp4` | 用 ppt2video 出过的成片做真实端到端（旁边要有 `deck_build\`）；不给就用示例音频拼一页最小成片 |
| `-TorchVersion 2.8.0` | 换 torch 版本（必须有对应的 mmcv 预编译轮子：2.7.0 / 2.7.1 / 2.8.0 / 2.9.0 / 2.9.1） |
| `-GitHubPrefix https://gh-proxy.com/` | GitHub 直连慢时加代理前缀 |
| `-SkipInstall` / `-SkipWeights` / `-SkipE2E` | 重跑时跳过已完成的阶段 |

跑完把 `<Root>\verify_report.md` 发回来（失败时连同终端最后几十行报错）。全部 PASS 后，报告末尾会给出以后直接可用的
`--driver-cwd` / `--driver-cmd @driver_cmd.txt` 参数。

## 脚本做了什么（以及为什么不是官方 README 的装法）

| 步骤 | 脚本的选择 | 原因 |
|---|---|---|
| Python | `uv` 安装 3.10 建 venv（`--seed` 带 pip） | 官方要求 3.10；`xtcocotools` 只有 ≤3.11 的 Windows 轮子；`chumpy` 的 setup.py 要 import pip |
| torch | `torch==2.7.1` cu128（可换 2.8/2.9） | RTX 50 系是 sm_120，官方 README 的 torch 2.0.1/cu118 不含该架构，需要 torch ≥ 2.7 的 cu128 构建 |
| mmcv | MiroPsota 预编译 `mmcv==2.2.0+a8073c7pt<torch>cu128` | 官方 `mim install mmcv==2.0.1` 没有新 torch 的轮子，源码编译在 Windows 上要 MSVC + 与 torch 一致的 CUDA 工具链（本机装的是 CUDA 13.1，不匹配 cu128） |
| mmpose | `mmpose==1.3.2`，不装 mmdet | mmpose 1.1.0 的版本门槛是 mmcv ≤ 2.1.0，与 2.2.0 轮子冲突；1.3.2 放宽到 < 3.0。MuseTalk 的 `preprocessing.py` 只 import mmpose（DWPose）+ 自带的 `face_detection`，不需要 mmdet |
| requirements | 去掉 tensorflow / tensorboard / gradio | 推理用不到，且 tensorflow 2.12 没有 3.10 以外的新轮子 |
| torch.load | `musetalk_driver.py` 默认给 `torch.load` 打 `weights_only=False` 补丁 | torch ≥ 2.6 默认 `weights_only=True`，MuseTalk 的 pickled 权重读不进来 |
| ffmpeg | BtbN 的 win64 gpl 构建，解压到 `<Root>\ffmpeg` | MuseTalk 在 Windows 上需要 `--ffmpeg_path`；驱动脚本把它透传 |
| 权重 | `huggingface-cli download`，`HF_ENDPOINT=https://hf-mirror.com` | 复刻官方 `download_weights.bat` 的 6 个仓库；`s3fd` 人脸检测权重另从 adrianbulat.com 预取到 `~/.cache/torch/hub/checkpoints/` |

参考资料：MuseTalk README 与 `requirements.txt`（https://github.com/TMElyralab/MuseTalk ）、Blackwell 上的社区安装记录
（https://askaillex.com/guides/musetalk-lip-sync-rtx-5090/ 、https://zenn.dev/toki_mwc/articles/94b612a28391bc 、
https://github.com/TMElyralab/MuseTalk/issues/409 ）、预编译 mmcv 轮子索引（https://github.com/MiroPsota/torch_packages_builder ）。

## 常见失败与处理

| 现象 | 处理 |
|---|---|
| `torch.cuda.is_available()` 为 False | 驱动需 ≥ 570；确认装的是 cu128 轮子（`pip show torch` 版本带 `+cu128`） |
| `mmcv` 找不到匹配版本 | `-TorchVersion` 与轮子标签必须完全一致；用浏览器打开 https://miropsota.github.io/torch_packages_builder/mmcv/ 核对 |
| `from mmcv.ops import RoIAlign` 报 DLL 错 | torch 与 mmcv 的 CUDA 版本不一致，重装两者都用 cu128 |
| `chumpy` / `xtcocotools` 编译失败 | 确认 venv 是 3.10（`xtcocotools` 有 cp310 轮子）；仍失败则装 Visual Studio Build Tools 的 C++ 工作负载 |
| 推理时下载 `s3fd-619a316812.pth` 超时 | 手动下载 https://www.adrianbulat.com/downloads/python-fan/s3fd-619a316812.pth 放到 `%USERPROFILE%\.cache\torch\hub\checkpoints\` |
| 显存不足 | `musetalk_driver.py --use-float16`（脚本已开）再加 `--extra "--batch_size 4"` |
| 口型片段有原背景 | 参考视频在纯色背景前拍，`avatar_pip.py --chroma 0x00FF00:0.12:0.08` |

## WSL2 路线（备选）

如果 Windows 原生装不上 mmlab 系列，WSL2（Ubuntu 22.04 + CUDA 12.8 工具链）是社区验证最多的路线：
torch cu128 → `MMCV_WITH_OPS=1 FORCE_CUDA=1 TORCH_CUDA_ARCH_LIST=12.0 pip install mmcv==2.1.0 --no-build-isolation`（约 4 分钟）
→ `mmdet==3.2.0 mmpose==1.1.0`。此时 `drivers/musetalk_driver.py` 不需要改，只是 `--ffmpeg-path` 换成 Linux 路径。
