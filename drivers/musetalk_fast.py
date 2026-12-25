"""Scoped MuseTalk optimizations: reuse masks and stream frames to FFmpeg."""
from collections import OrderedDict
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import time


def choose_batch_size(total_gb, free_gb):
    if total_gb >= 24 and free_gb >= 20:
        return 32
    if total_gb >= 12 and free_gb >= 10:
        return 16
    return 8


@contextmanager
def multiscale_face_detection(detector, cv2):
    """Retry missed faces on smaller copies. MuseTalk still receives original-frame coordinates."""
    original = detector.get_detections_for_batch
    attempted = found = False
    reported = False

    def detect(images):
        nonlocal attempted, found, reported
        boxes = list(original(images))
        for index, box in enumerate(boxes):
            if box is not None:
                continue
            frame = images[index]
            height, width = frame.shape[:2]
            for edge in (640, 384, 256):
                scale = edge / max(width, height)
                if scale >= 1 or min(width, height) * scale < 64:
                    continue
                size = round(width * scale), round(height * scale)
                resized = cv2.resize(frame, size, interpolation=cv2.INTER_AREA)
                candidate = original(resized[None, ...])[0]
                if candidate is None:
                    continue
                x1, y1, x2, y2 = (max(0, min(full, round(value * full / small)))
                                  for value, full, small in zip(candidate, (width, height) * 2, size * 2))
                if x2 > x1 and y2 > y1:
                    boxes[index] = (x1, y1, x2, y2)
                    if not reported:
                        print(f"[人脸检测] 原尺寸漏检，已在 {size[0]}×{size[1]} 找到人脸，继续使用原图生成口型。", flush=True)
                        reported = True
                    break
        attempted |= bool(boxes)
        found |= any(box is not None for box in boxes)
        return boxes

    detector.get_detections_for_batch = detect
    try:
        yield
    except ZeroDivisionError:
        # Upstream prints mean landmark offsets even when every frame was missed.
        if not attempted or found:
            raise
        raise ValueError("参考素材中未检测到人脸，请换用一张脸部清晰、正面且无遮挡的照片或视频。") from None
    finally:
        detector.get_detections_for_batch = original


def quantize_vae_image(image):
    """Match upstream NumPy FP32 rounding, then transfer contiguous BGR bytes."""
    import torch
    # Multiplication must follow conversion to FP32: doing this in FP16 changes
    # pixels near rounding boundaries. torch.round and numpy.round use ties-to-even.
    pixels = (image.detach().float() * 255).round().to(dtype=torch.uint8)
    return pixels.flip(1).permute(0, 2, 3, 1).contiguous().cpu().numpy()


@contextmanager
def cuda_vae_postprocessing(enabled=True, vae_class=None):
    """Scope CUDA-only postprocessing to a task, including already loaded VAEs.

    CPU/fake-tensor callers retain the original implementation. ``enabled=False``
    is an internal A/B switch and does not require importing MuseTalk or PyTorch.
    """
    if not enabled:
        yield
        return
    if vae_class is None:
        from musetalk.models.vae import VAE
        vae_class = VAE
    original = vae_class.decode_latents

    def decode_latents(self, latents):
        if not getattr(latents, "is_cuda", False):
            return original(self, latents)
        # Keep VAE decoding and normalization identical to the pinned upstream.
        latents = (1 / self.scaling_factor) * latents
        image = self.vae.decode(latents.to(self.vae.dtype)).sample
        image = (image / 2 + 0.5).clamp(0, 1)
        return quantize_vae_image(image)

    vae_class.decode_latents = decode_latents
    try:
        yield
    finally:
        vae_class.decode_latents = original


class MaskCache:
    def __init__(self, max_entries=16):
        self.entries = OrderedDict()
        self.max_entries = max_entries
        self.hits = self.misses = 0

    def get(self, image, parameters, compute):
        return self.get_bytes(image.mode, image.size, image.tobytes(), parameters, compute)

    def get_bytes(self, mode, size, pixels, parameters, compute):
        key = (mode, size, hashlib.sha1(pixels).digest(), parameters)
        if key in self.entries:
            self.hits += 1
            self.entries.move_to_end(key)
            return self.entries[key]
        self.misses += 1
        value = compute()
        self.entries[key] = value
        if len(self.entries) > self.max_entries:
            self.entries.popitem(last=False)
        return value


def preferred_ffmpeg():
    portable = Path(__file__).resolve().parents[1] / ".gpu-lab/ffmpeg_compat/bin/ffmpeg.exe"
    return str(portable) if os.name == "nt" and portable.is_file() else shutil.which("ffmpeg") or "ffmpeg"


def nvenc_available(ffmpeg):
    try:
        result = subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "color=s=256x256:r=25",
            "-frames:v", "1", "-c:v", "h264_nvenc", "-preset", "p4", "-f", "null", "-"],
            capture_output=True, timeout=15)
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


class RawVideoWriter:
    def __init__(self, output, width, height, fps, ffmpeg=None, encoder="libx264"):
        self.output = Path(output)
        self.width, self.height = width, height
        self.frames = 0
        self.closed = False
        self.errors = tempfile.TemporaryFile()
        if width < 256 or height < 256:
            encoder = "libx264"
        ffmpeg = ffmpeg or preferred_ffmpeg()
        command = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "bgr24",
                   "-s", f"{width}x{height}", "-r", str(fps), "-i", "pipe:0", "-an", "-c:v", encoder]
        command += ["-preset", "p4", "-qp", "18"] if encoder == "h264_nvenc" else ["-preset", "veryfast", "-crf", "18", "-threads", "4"]
        command += ["-pix_fmt", "yuv420p", "-movflags", "+faststart", str(self.output)]
        self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=self.errors)

    def write(self, pixels):
        if self.closed or len(pixels) != self.width * self.height * 3:
            raise ValueError("视频帧尺寸不一致或编码器已关闭")
        try:
            self.process.stdin.write(pixels)
        except BrokenPipeError as exc:
            self.close()
            raise RuntimeError("FFmpeg 帧编码管道中断") from exc
        self.frames += 1

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            try:
                self.process.stdin.close()
            except BrokenPipeError:
                pass
            code = self.process.wait(timeout=120)
            self.errors.seek(0)
            diagnostic = self.errors.read().decode("utf-8", "replace")
            if code or not self.frames:
                raise RuntimeError(f"FFmpeg 视频编码失败（{code}）: {diagnostic[-4000:]}")
        finally:
            self.errors.close()

    def abort(self):
        if not self.closed:
            self.closed = True
            self.process.kill()
            self.process.wait(timeout=10)
            self.process.stdin.close()
            self.errors.close()


def make_cached_blender(blending, cv2, np, Image, cache=None):
    cache = cache if cache is not None else MaskCache()
    def get_image(image, face, face_box, upper_boundary_ratio=0.5, expand=1.5, mode="raw", fp=None):
        crop_box, _ = blending.get_crop_box(face_box, expand)
        x, y, x1, y1 = face_box
        xs, ys, xe, ye = crop_box
        parameters = (tuple(face_box), upper_boundary_ratio, expand, mode, id(fp), image.shape)
        region = image[max(0, ys):min(image.shape[0], ye), max(0, xs):min(image.shape[1], xe)]
        def compute_mask():
            body = Image.fromarray(image[:, :, ::-1])
            face_large = body.crop(crop_box)
            parsed = blending.face_seg(face_large, mode=mode, fp=fp)
            small = parsed.crop((x-xs, y-ys, x1-xs, y1-ys))
            mask = Image.new("L", face_large.size, 0)
            mask.paste(small, (x-xs, y-ys, x1-xs, y1-ys))
            boundary = int(mask.height * upper_boundary_ratio)
            modified = Image.new("L", face_large.size, 0)
            modified.paste(mask.crop((0, boundary, mask.width, mask.height)), (0, boundary))
            kernel = int(0.05 * face_large.width // 2 * 2) + 1
            return cv2.GaussianBlur(np.array(modified), (kernel, kernel), 0)
        mask = cache.get_bytes("BGR", region.shape, region.tobytes(), parameters, compute_mask)
        result = image.copy()
        left, top = max(0, x), max(0, y)
        right, bottom = min(image.shape[1], x1), min(image.shape[0], y1)
        if right > left and bottom > top:
            alpha = mask[top-ys:bottom-ys, left-xs:right-xs].astype(np.uint16)[:, :, None]
            foreground = face[top-y:bottom-y, left-x:right-x].astype(np.uint16)
            background = result[top:bottom, left:right].astype(np.uint16)
            result[top:bottom, left:right] = ((foreground * alpha + background * (255-alpha) + 127) // 255).astype(np.uint8)
        return result
    return get_image, cache


def _argument(arguments, name, default=None):
    try:
        return arguments[arguments.index(name) + 1]
    except ValueError:
        return default


@contextmanager
def accelerated_inference(arguments, mask_cache=None, cuda_vae=True):
    """Patch only this inference subprocess; downloaded upstream files stay intact."""
    import cv2
    import numpy as np
    from PIL import Image
    from omegaconf import OmegaConf
    from musetalk.utils import blending, preprocessing
    config_path = _argument(arguments, "--inference_config")
    result_dir = _argument(arguments, "--result_dir")
    version = _argument(arguments, "--version", "v15")
    default_fps = float(_argument(arguments, "--fps", "25"))
    tasks = OmegaConf.load(config_path)
    settings = {}
    for task in tasks.values():
        video, audio = Path(task["video_path"]), Path(task["audio_path"])
        basename = video.name.split(".")[0] + "_" + audio.name.split(".")[0]
        folder = (Path(result_dir) / version / basename).resolve()
        fps = default_fps
        if video.suffix.lower() in (".avi", ".mp4", ".mov", ".flv", ".mkv"):
            cap = cv2.VideoCapture(str(video))
            fps = cap.get(cv2.CAP_PROP_FPS) or default_fps
            cap.release()
        settings[folder] = {"temp": folder.parent / ("temp_" + basename + ".mp4"), "fps": fps}
    ffmpeg = preferred_ffmpeg()
    encoder = "h264_nvenc" if nvenc_available(ffmpeg) else "libx264"
    print(f"[加速] 原始帧直接编码：{encoder}；复用参考照片遮罩；不写逐帧 PNG", flush=True)
    original_blender, original_write, original_system = blending.get_image, cv2.imwrite, os.system
    original_threads = cv2.getNumThreads()
    cv2.setNumThreads(2)
    cached_blender, cache = make_cached_blender(blending, cv2, np, Image, cache=mask_cache)
    writers = {}
    start = time.perf_counter()
    def write_frame(filename, frame, *args, **kwargs):
        path = Path(filename)
        folder = path.parent.resolve()
        if folder not in settings or not (path.suffix.lower() == ".png" and path.stem.isdigit()):
            return original_write(filename, frame, *args, **kwargs)
        if folder not in writers:
            writers[folder] = RawVideoWriter(settings[folder]["temp"], frame.shape[1], frame.shape[0],
                                             settings[folder]["fps"], ffmpeg, encoder)
        writer = writers[folder]
        writer.write(frame.tobytes())
        if writer.frames % 250 == 0:
            print(f"[加速] 已合成 {writer.frames} 帧；遮罩复用 {cache.hits} 次", flush=True)
        return True
    def system(command):
        tokens = shlex.split(command, posix=os.name != "nt")
        tokens = [token[1:-1] if len(token) > 1 and token[0] == token[-1] == '"' else token for token in tokens]
        if not tokens:
            return original_system(command)
        output = Path(tokens[-1]).resolve()
        for folder, settings_entry in settings.items():
            temporary = settings_entry["temp"].resolve()
            if output == temporary and "image2" in tokens:
                if folder not in writers:
                    raise RuntimeError("MuseTalk 没有生成可编码的人脸帧")
                writers[folder].close()
                return 0
            inputs = [tokens[i + 1] for i, token in enumerate(tokens[:-1]) if token == "-i"]
            if len(inputs) == 2 and Path(inputs[1]).resolve() == temporary:
                result = subprocess.run([ffmpeg, "-y", "-v", "error", "-i", inputs[0], "-i", str(temporary),
                                         "-c:v", "copy", "-c:a", "aac", str(output)], capture_output=True)
                if result.returncode:
                    raise RuntimeError(result.stderr.decode("utf-8", "replace")[-4000:])
                return 0
        return original_system(command)
    blending.get_image, cv2.imwrite, os.system = cached_blender, write_frame, system
    try:
        with multiscale_face_detection(preprocessing.fa, cv2), cuda_vae_postprocessing(enabled=cuda_vae):
            if cuda_vae:
                print("[加速] VAE 像素量化和 RGB/BGR 转换在 CUDA 完成，仅传输 uint8 帧", flush=True)
            yield
    finally:
        blending.get_image, cv2.imwrite, os.system = original_blender, original_write, original_system
        cv2.setNumThreads(original_threads)
        for writer in writers.values():
            writer.abort()
        print(f"[加速] 遮罩计算 {cache.misses} 次、复用 {cache.hits} 次；直接编码 {sum(w.frames for w in writers.values())} 帧；总耗时 {time.perf_counter()-start:.1f}s", flush=True)
