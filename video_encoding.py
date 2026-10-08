"""Shared H.264 selection: tested NVENC, bounded CPU fallback, stable format.

CQ and CRF are different rate controls. The requested quality number is reused
as NVENC CQ (lower is better); x264 keeps the exact CRF/preset. CRF 0 explicitly
retains x264 lossless encoding because NVENC CQ 0 means automatic quality.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from functools import lru_cache
import os
from pathlib import Path
import shutil
import subprocess


_PRESET_MAP = {"ultrafast": "p1", "superfast": "p1", "veryfast": "p2", "faster": "p3",
               "fast": "p3", "medium": "p4", "slow": "p5", "slower": "p6",
               "veryslow": "p7", "placebo": "p7"}
_CPU_PRESET = {"p1": "ultrafast", "p2": "veryfast", "p3": "fast", "p4": "medium",
               "p5": "slow", "p6": "slower", "p7": "veryslow"}
_runtime_failed: set[str] = set()


def preferred_ffmpeg() -> str:
    portable = Path(__file__).resolve().parent / ".gpu-lab/ffmpeg_compat/bin/ffmpeg.exe"
    if os.name == "nt" and portable.is_file():
        return str(portable)
    return shutil.which("ffmpeg") or "ffmpeg"


def _candidates(ffmpeg=None):
    if ffmpeg is not None:
        return [str(ffmpeg)]
    return list(dict.fromkeys([preferred_ffmpeg(), shutil.which("ffmpeg") or "ffmpeg"]))


@lru_cache(maxsize=16)
def nvenc_available(ffmpeg: str) -> bool:
    """One real 256px frame proves driver/API availability, without a benchmark."""
    command = [str(ffmpeg), "-hide_banner", "-v", "error", "-filter_threads", "1", "-threads", "1",
               "-f", "lavfi", "-i", "color=s=256x256:r=25", "-frames:v", "1", "-an",
               "-c:v", "h264_nvenc", "-preset", "p4", "-rc", "vbr", "-cq", "20", "-b:v", "0",
               "-pix_fmt", "yuv420p", "-profile:v", "high", "-f", "null", "-"]
    try:
        result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=15,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def validate_encoder_options(mode="auto", *, crf=20, preset="medium", cpu_threads=4):
    if mode not in {"auto", "nvenc", "cpu"}:
        raise ValueError("video_encoder 必须为 auto、nvenc 或 cpu")
    if type(cpu_threads) is not int or not 1 <= cpu_threads <= 32:
        raise ValueError("cpu_threads 必须是 1–32 的整数")
    if type(crf) is not int or not 0 <= crf <= 51:
        raise ValueError("crf 必须是 0–51 的整数")
    if mode == "nvenc" and crf == 0:
        raise ValueError("NVENC CQ 0 不表示无损；--crf 0 请使用 --video-encoder cpu 或 auto")
    if preset not in _PRESET_MAP and preset not in _CPU_PRESET:
        raise ValueError("preset 必须是 x264 的 ultrafast…placebo 或 NVENC 的 p1…p7")


@dataclass(frozen=True)
class EncoderChoice:
    mode: str
    codec: str
    ffmpeg: str
    crf: int
    preset: str
    cpu_threads: int
    reason: str = ""

    def global_args(self) -> list[str]:
        return ["-filter_threads", str(self.cpu_threads), "-filter_complex_threads", str(self.cpu_threads)]

    def input_args(self) -> list[str]:
        return ["-threads", str(self.cpu_threads)]

    def video_args(self, still_image=False) -> list[str]:
        if self.codec == "h264_nvenc":
            return ["-c:v", "h264_nvenc", "-preset", self.preset, "-tune", "hq", "-rc", "vbr",
                    "-cq", str(self.crf), "-b:v", "0", "-profile:v", "high", "-pix_fmt", "yuv420p"]
        arguments = ["-c:v", "libx264", "-preset", self.preset, "-crf", str(self.crf),
                     "-threads", str(self.cpu_threads), "-pix_fmt", "yuv420p"]
        if self.crf:
            arguments += ["-profile:v", "high"]
        if still_image:
            arguments += ["-tune", "stillimage"]
        return arguments


def select_video_encoder(mode="auto", *, crf=20, preset="medium", cpu_threads=4, size=None, ffmpeg=None,
                         gpu_preset=None) -> EncoderChoice:
    validate_encoder_options(mode, crf=crf, preset=preset, cpu_threads=cpu_threads)
    if gpu_preset is not None and gpu_preset not in _CPU_PRESET:
        raise ValueError("内部 GPU 预置必须为 p1–p7")
    cpu_binary = str(ffmpeg) if ffmpeg is not None else shutil.which("ffmpeg") or preferred_ffmpeg()
    cpu_preset = _CPU_PRESET.get(preset, preset)
    def cpu(reason):
        return EncoderChoice(mode, "libx264", cpu_binary, crf, cpu_preset, cpu_threads, reason)
    if mode == "cpu":
        return cpu("显式 CPU 编码")
    if crf == 0:
        return cpu("CRF 0 保留 x264 无损语义")
    if size is not None and (len(size) != 2 or any(type(part) is not int or part <= 0 for part in size)):
        raise ValueError("编码尺寸须为正整数宽、高")
    if size is not None and min(size) < 256:
        if mode == "nvenc":
            raise ValueError("当前 NVENC 兼容策略要求宽、高至少 256；请使用 auto/cpu 或增大编码尺寸")
        return cpu("小尺寸使用兼容的 CPU 编码")
    for binary in _candidates(ffmpeg):
        if mode == "auto" and binary in _runtime_failed:
            continue
        if nvenc_available(binary):
            selected_preset = preset if preset in _CPU_PRESET else gpu_preset or _PRESET_MAP[preset]
            return EncoderChoice(mode, "h264_nvenc", binary, crf, selected_preset, cpu_threads,
                                 "NVENC 单帧可用性验证通过")
    if mode == "nvenc":
        raise RuntimeError("NVENC 编码不可用：实际单帧验证失败，请检查 NVIDIA 驱动/FFmpeg，或选择 auto/cpu")
    return cpu("NVENC 不可用，自动回退 CPU")


def run_video_encode(factory, *, runner, mode="auto", crf=20, preset="medium", cpu_threads=4,
                     size=None, ffmpeg=None, progress=None, runner_kwargs=None, gpu_preset=None) -> EncoderChoice:
    """Run an argv factory; auto retries CPU once and returns the actual codec.

    The caller owns destination staging/publication and timing validation. A
    cancelled task is never retried. Factory validation errors are not hidden.
    """
    choice = select_video_encoder(mode, crf=crf, preset=preset, cpu_threads=cpu_threads, size=size, ffmpeg=ffmpeg,
                                  gpu_preset=gpu_preset)
    emit = progress or (lambda _message: None)
    emit(f"视频编码：{choice.codec}，预置 {choice.preset}，CPU编解码/滤镜各限 {cpu_threads} 线程（{choice.reason}）")
    command = factory(choice)
    try:
        runner(command, **(runner_kwargs or {}))
        return choice
    except (OSError, RuntimeError, subprocess.SubprocessError) as gpu_error:
        if choice.codec != "h264_nvenc":
            raise
        if mode != "auto":
            raise RuntimeError(f"NVENC 编码失败（显式 nvenc 模式不自动改用 CPU）：{gpu_error}") from gpu_error
        _runtime_failed.add(choice.ffmpeg)
        fallback = select_video_encoder("cpu", crf=crf, preset=preset, cpu_threads=cpu_threads, size=size, ffmpeg=ffmpeg)
        fallback = replace(fallback, mode=mode, reason="NVENC 运行失败，已改用受限线程 CPU")
        emit(f"NVENC 编码未成功，改用 CPU {cpu_threads} 线程继续：{gpu_error}")
        try:
            runner(factory(fallback), **(runner_kwargs or {}))
        except (OSError, RuntimeError, subprocess.SubprocessError) as cpu_error:
            raise RuntimeError(f"NVENC 和 CPU 编码均失败。NVENC：{gpu_error}\nCPU：{cpu_error}") from cpu_error
        return fallback
