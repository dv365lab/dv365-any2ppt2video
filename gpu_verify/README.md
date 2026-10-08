# Windows RTX 5090 验证

从仓库根目录运行：

```powershell
powershell -ExecutionPolicy Bypass -File gpu_verify/verify_musetalk_win.ps1
```

默认在 `.gpu-lab` 建立 Python 3.10 虚拟环境，固定 PyTorch 2.7.1/cu128 与 MuseTalk 源码，下载官方权重，
用 3 秒示例音频进行真实 GPU 推理，再通过 `avatar_pip.py --driver cmd` 合成一段实际画中画视频。
模型、uv、Hugging Face、torch 和临时目录都位于该目录。默认至少需要 25 GB 可用空间。
`git`、`nvidia-smi` 必须在 PATH。缺少 `uv` 或 `ffmpeg/ffprobe` 时会下载项目内的便携版，
核对发行接口提供的 SHA256 后解压，仅为当前进程加入 PATH；不会安装系统级应用。

常用参数：`-Root <ASCII无空格目录>`、`-Ref <参考素材>`、`-Deck <既有成片>`、`-SmokeSeconds 3`。
默认直接使用 Hugging Face，网络需要时可传 `-HfEndpoint https://hf-mirror.com`。
大权重采用 4 路 HTTP Range 下载，验证精确分段范围并检查最终官方 SHA256；
已有顺序下载 `.part` 前缀和已完成分片会保留，恢复运行无需重新从零下载。
`-SkipInstall` 与 `-SkipWeights` 用于恢复已完整安装的环境；`-SkipE2E` 仅验证模型。

文件：

- `.gpu-lab/verify_report.md`：步骤结果；`.gpu-lab/native_commands.log`：真实子命令 stdout/stderr 与退出码；
  `.gpu-lab/verify_console.log`：PowerShell 转录（不是原生命令日志的替代品）。
- `gpu_verify/reports/latest_musetalk.md/.log`：每次运行结束时复制的报告。
- `gpu_verify/reports/latest_native_commands.log`：归档的原生命令日志。
- `.gpu-lab/MuseTalk/models/download_manifest.json`：模型 revision 与 SHA256。
- `.gpu-lab/out/demo_musetalk.mp4`：单次真实模型结果。
- `.gpu-lab/out/final_avatar.mp4`：端到端合成结果。
- `.gpu-lab/driver_cmd.txt`：后续 `avatar_pip.py --driver-cmd @文件` 可复用的命令。

只有报告中的真实推理与端到端步骤均 PASS 才表示整个 GPU 接线已跑通。
安装成功、假模型单测通过或语法解析成功均不表示模型已经验证。

RTX 5090 依赖组合需要一处明确兼容调整：MMPose 的 DWPose 骨干依赖 MMDetection 3.3.0，
它把 MMCV 上限写成 `<2.2.0`，而可用 Windows cu128 轮子是 MMCV 2.2.0。
`patch_mmdet_compat.py` 只在精确匹配这两个包版本时将上限改为 `<2.3.0`，保留原文件备份，
不会篡改包的版本号。此组合需以本仓库真实推理报告为准，不表示上游已承诺全量功能兼容。
