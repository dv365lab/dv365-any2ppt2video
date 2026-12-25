# 数字人驱动

这三个适配器统一接受 `--audio`、`--ref`、`--out`。将命令放入 UTF-8 文本文件，再用
`avatar_pip.py --driver cmd --driver-cmd @driver_cmd.txt` 调用。每个模型使用自己的 Python 环境。

## MuseTalk

```powershell
python drivers/musetalk_driver.py --audio page.wav --ref me.mp4 --out page.mp4 --repo F:/path/MuseTalk --use-float16
powershell -ExecutionPolicy Bypass -File gpu_verify/verify_musetalk_win.ps1
```

默认模型是 v1.5；`--version v1` 使用旧模型。`--dry-run` 输出配置与命令。
`--work-dir` 应是无空格的 ASCII 目录，因为上游的 FFmpeg 命令通过 shell 调用。
音频、参考图/视频复制为安全文件名；图片目录按文件名排序并重编号。

单张参考照片会在临时目录转换为无损 FFV1 单帧视频，并向右/下各最多补 1 像素至偶数尺寸。
这避免上游 yuv420p 编码拒绝奇数尺寸，以及图片分支清理时 `save_dir_full` 未定义的问题；原照片不改动。
如果 MuseTalk 在原图上漏检人脸，会按长边 640、384、256 像素依次尝试比原图小的尺寸。
检测成功后，人脸框会映射回原图，口型仍按原始分辨率生成。若始终检测不到人脸，请改用脸部清晰且无遮挡的正面素材。
输出会先经 ffprobe 校验，损坏的临时 MP4 不会发布为成品。

兼容启动器仅对官方 `models/dwpose/dw-ll_ucoco_384.pth` 以及旧 tar 格式的
`models/face-parse-bisent/resnet18-5c106cde.pth` 采用旧式加载。
其他路径、文件流以及显式的 `weights_only=True` 不受影响，退出时恢复原加载函数。
权重下载器记录来源 revision 与 SHA256；大文件用 Hugging Face 公布的 LFS SHA256 校验。

## LatentSync

```powershell
python drivers/latentsync_driver.py --audio page.wav --ref me.mp4 --out page.mp4 --repo F:/path/LatentSync
```

参考素材必须是视频。默认参数对应官方当前 512 模型：
`configs/unet/stage2_512.yaml`、`checkpoints/latentsync_unet.pt`。
`--config`、`--checkpoint`、`--steps`、`--guidance` 可覆盖，`--dry-run` 用于接入前检查。
必须先按官方说明安装该项目与权重；这里不会把两个模型的依赖混装。

## Duix Avatar

```powershell
python drivers/duix_driver.py --audio page.wav --ref me.mp4 --out page.mp4 --shared-dir F:/Duix/assets --server-root /code/data
```

需要已经启动的本地 Duix Docker 服务，以及主机和容器都可见的素材目录。
`--shared-dir` 指向主机挂载目录，`--server-root` 是相同目录在容器内的路径。
如果服务使用相对素材路径，可以不传 `--server-root`。
默认接口为 `http://127.0.0.1:8383/easy`，可用 `--endpoint` 指向现有部署。

适配器复制输入到共享目录的 `ppt2video_jobs/<唯一编号>`，提交任务并轮询；只有状态 2 才复制结果。
状态 3、接口错误或超时都会返回失败。输入与服务输出保留在共享目录，便于服务重试与排错。
返回结果必须在挂载目录内，不接受跳到其他目录的路径。

## 验证范围与来源

`tests/test_drivers.py` 覆盖命令参数、中文/空格路径暂存、限定权重兼容、Duix 本地 HTTP 模拟、失败/超时、
目录边界及真实 FFmpeg 烟雾片生成。这些测试不等同于模型画质验收。
本机 MuseTalk 真实推理进展和输出见 `gpu_verify/reports/`；LatentSync 与 Duix 尚未在本项目环境加载真实模型。

已核对的官方接口（2026-10-07）：

- [MuseTalk inference](https://github.com/TMElyralab/MuseTalk/blob/0a89dec45a0192b824e3cf4daf96c239440c5ed8/scripts/inference.py)
- [LatentSync inference](https://github.com/ByteDance/LatentSync/blob/main/scripts/inference.py)
- [Duix 提交与轮询](https://github.com/duixcom/Duix-Avatar/blob/main/src/main/api/f2f.js)
- [Duix 状态及结果处理](https://github.com/duixcom/Duix-Avatar/blob/main/src/main/service/video.js)
- [MMPose 1.3.2 兼容门槛](https://github.com/open-mmlab/mmpose/blob/v1.3.2/mmpose/__init__.py)

MMCV 的 Windows cu128 预编译包来自 [MiroPsota 构建项目](https://github.com/MiroPsota/torch_packages_builder)，
不是 OpenMMLab 官方二进制分发；版本已在安装脚本中固定。
