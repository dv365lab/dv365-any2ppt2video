# 视频编码与 MuseTalk 性能验证

日期：2026-10-07。机器：RTX 5090 32GB、Ryzen 9 9950X。

## 当前编码策略与取舍（ppt2video 0.7.0 / avatar_pip 0.5.0）

本轮主要降低 CPU 开销，不能据此保证整片墙钟时间变短。共享 `video_encoding.py` 为 PPT 主视频、片头片尾规范化、拼接，以及数字人片段归一化、黑场、待机与最终合成选择 H.264 编码器：

- `--video-encoder auto` 默认实际编码一帧验证 NVENC；不可用时选择 CPU，运行中失败则最多回退 CPU 重试一次。
- `--video-encoder nvenc` 要求 GPU 编码成功，失败直接报告；`cpu` 固定使用 libx264。
- `--cpu-threads 4` 默认分别限制 FFmpeg 解码、滤镜和 CPU 编码，范围 1–32。各模块/输入可能有独立线程池，整个进程仍可能多于 4 个线程。
- 数字人轨中途从 NVENC 回退 CPU 时，已完成片段从原素材或原始口型缓存重新编码，统一本次拼接的编码参数。

仅静态 PPT 主编码在预置值为 `medium` 时使用 NVENC `p1`；CPU 路径仍为 `medium`。显式 `--preset p1` 至 `p7` 可锁定 GPU 预置，其他值与片头片尾、拼接、动态素材继续按映射处理。编码仍有 CPU 解码/滤镜工作，NVENC 编码与 MuseTalk 的 CUDA 推理是不同阶段。

### 静态 PPT 与片段归一化

用户长任务自然结束后，以同一 FFmpeg 交错运行两轮。结果来自 [encoding_benchmark_p1/report.json](../.verification/encoding_benchmark_p1/report.json)：

| 样本 | 原全核 CPU：墙钟 / CPU 核秒 | GPU：墙钟 / CPU 核秒 | 解读 |
|---|---:|---:|---|
| 静态 PPT，GPU p1 对比 CPU medium | 2.127 秒 / 24.492 | 2.176 秒 / 1.422 | 耗时接近，GPU 本次略慢约 2.3%；CPU 核秒减少 94.2% |
| 数字人片段归一化，短样本 | 0.417 秒 / 6.344 | 0.614 秒 / 2.422 | CPU 核秒减少 61.8%，墙钟时间增加约 0.20 秒 |

另测限制为 4 线程的 CPU 静态 PPT 编码，墙钟为 3.787 秒、CPU 核秒为 14.492。CPU 核秒是各线程占用 CPU 时间的合计，可高于墙钟秒数；这些减少比例不是任务管理器整机利用率的下降百分比。

静态 PPT 在 10、30、50 秒抽帧与基准比较，SSIM 最低为 **0.999255**。片段归一化的三个抽样值为 0.990256–0.992903。两种编码器的有损输出不要求像素完全相同，`CRF` 和 NVENC `CQ` 也不是相同的质量标尺；详细数据保存在报告中。这是局部编码基准，不包含模型加载、推理、TTS 或完整视频流程。

第一轮测试时用户长任务仍在运行，GPU 使用 p4。静态 PPT 的 GPU 耗时为 **4.074 秒**，旧全核 CPU 为 **2.407 秒**，GPU 慢约 **69%**，尽管 CPU 核秒下降约 92%。该不利结果保留在 [encoding_benchmark/report.json](../.verification/encoding_benchmark/report.json)，不能将它表述为加速；并发 p4 与后来的 p1 两组也不是单变量对比。

### VAE 后处理微基准

VAE 输出后的像素量化、舍入和 RGB→BGR 转换现在在 CUDA 上完成，仅回传连续 uint8 帧。CPU 张量和测试替身调用原实现；补丁只作用于任务内存，未修改上游源码。FP32 舍入顺序保留，避免 FP16 边界像素变化。

基准输入为 `32×3×256×256`、FP16，每种实现预热 3 次、交错测量 15 次，每次同步 GPU。所有调用的输出逐像素相等。中位时间从 **10.361 毫秒**降至 **0.957 毫秒**，比值 **10.82×**；每批传回主机的数据从 12 MiB 减到 6 MiB。证据：[cuda_vae_postprocessing_benchmark.json](../.verification/cuda_vae_postprocessing_benchmark.json)。

该数字只覆盖后处理，不包括 VAE/模型推理、加载、整帧融合或视频编码，不能外推为整片快 10.82 倍。实际推理片段缓存仍包含 `drivers/musetalk_fast.py` 的哈希；升级后按新签名重建一次相关片段，旧文件不删除，之后相同版本和输入继续复用缓存。

### 未进入生产的全幅 CUDA 合成实验

曾测试 `overlay_cuda` 等全幅 GPU 滤镜。真实 120 秒样本的吞吐差异只有约 **1.6%**，且原生 CUDA 解码暴露了编码高度填充，部分 1080p 探针输出成 1088 高。后续做过短片裁切核对，但该整条路线没有进入生产。

生产流程保留受限 CPU 滤镜，由编码策略选择 NVENC 或 CPU；这些实验结果不计入已上线的加速。证据：[real120_ab.json](../.verification/avatar_cuda_probe/real120_ab.json)、[cuda_crop_findings.json](../.verification/avatar_cuda_probe/cuda_crop_findings.json)。最终端到端验收单列于 [VERIFICATION.md](VERIFICATION.md)。

## 进一步加速：常驻模型与流水并行（avatar_pip 0.4.0）

以下为此前版本的历史验证记录。

新任务默认在进程内保留模型与参考素材，避免每页重新启动 Python、读取权重和重复预处理。模型、Whisper、参考位置/latent、遮罩跨页复用，音频特征仍按各页重新提取。进程仅属于当前任务，结束或失败会关闭。

GPU 生成与图像合成通过容量 64 的帧队列并行，保持顺序与错误传播。转换作用于已固定的上游代码的内存副本；未修改 `.gpu-lab/MuseTalk/scripts/inference.py`。可用 `--musetalk-single-shot` 回到独立逐页进程。

实际连续两页短片检查：3 秒输入首次调用 19.366 秒，第二页 2.782 秒；PID 相同，模型和参考各准备一次，关闭后进程退出。长片检查使用两份相同 52.28 秒口播，共 104.56 秒，出片耗时 **94.796 秒**；上一版单页 53.401 秒的两页参考值为 106.802 秒，对比约 **11%** 改善。原任务同时仍在运行，结果属于本机参考，不是隔离的严格 A/B 基准。

长片为 `outputs/session_two_pages.mp4`，1920×1080、2,614 帧、104.560 秒。完整解码、音轨哈希相同、模型/人物准备次数检查均通过。证据为 `.verification/session_gpu_check.json`、`session_gpu_check.log`、`session_long_result.json`、`session_long.log`。推理阶段已经可接近满负载，新增加速主要减少加载等待和串行合成时间。

## 实际原因

原模型已经在 CUDA 上运行。用户看到低 GPU、高 CPU 的阶段主要是模型推理之后的图片处理：同一张照片的遮罩每帧重算，逐帧进行全幅 PIL 转换，并保存 PNG 后再次读取编码。

对正在运行的真实进程进行 10 秒、100Hz py-spy 采样，994 个样本无错误；`get_image` 出现在约 59% 的样本中。第 2 页已生成 1,839 个 PNG，共约 4.8GB。数据在 `.verification/musetalk_active_profile.json`。

## 修改

- 参考图像、位置和解析参数相同则复用遮罩。真实第 1 页 1,307 帧只计算一次遮罩、复用 1,306 次。
- 融合使用数组计算，保持 Pillow 原混合规则；完整照片、随机遮罩及越界裁切测试都与原算法逐像素相同。
- 生成帧走原始 BGR 管道直接编码，不保存生成帧 PNG；音频合成复制已编码的视频流。
- 空闲显存足够时使用 GPU 批量 32；中低显存为 16/8，全精度默认最多 8。CPU 的 OpenCV/PyTorch 线程限制为 2/4。
- 可用时使用 NVENC；不可用时自动使用受限线程的 libx264。项目内 FFmpeg 8.0.1 实际 NVENC 编码验证通过，系统 FFmpeg 9 因要求更新的 NVENC API 而失败。

兼容二进制来源为 [Gyan 官方构建归档](https://www.gyan.dev/ffmpeg/builds/) 的 8.0.1 发行文件，下载地址及 SHA256 保存在 `.gpu-lab/ffmpeg_compat/source.json`。未更换系统显卡驱动或系统 FFmpeg。

## 结果与范围

使用用户相同的第 1 页 52.28 秒配音和原照片进行实际 GPU 出片，最终耗时 **53.401 秒**。原先从截图中第 1 页开始至第 2 页开始为 **203 秒**，对比约 **3.8 倍**。原任务同时仍在运行；这不是隔离环境的严格基准，也不保证所有页面有相同比例。

推理阶段的 nvidia-smi 采样为 GPU 99–100%、显存约 15–20GB；同一时段整机 CPU 采样约 3%。后续合成阶段 CPU 另一次采样约 5%。这些是阶段采样，整个任务的利用率仍会变化，不以持续占满显卡为验收条件。

成片为 `outputs/performance_first_page.mp4`，1920×1080，1,307 帧，52.288 秒（含 AAC 尾部时间）；完整解码通过，原音轨 SHA256 一致。结果记录 `.verification/performance_result.json`，原生进度日志 `.verification/performance_fast.log`，融合/管道验证 `.verification/musetalk_fast_validation.json`。

该次验证中，旧主程序按页启动新推理子进程，因此后续页使用了当时更新的运行时加速；最终主合成仍使用启动时载入的代码。该段描述针对当次历史任务，不表示目前仍有任务运行。
