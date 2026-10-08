"""One stdin/stdout worker per video task; keeps GPU models resident across pages."""
import argparse
from contextlib import redirect_stdout
import copy
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
import traceback

from musetalk_driver import prepare_reference, validate_video
from musetalk_fast import MaskCache, accelerated_inference, choose_batch_size, preferred_ffmpeg
from musetalk_runtime import trusted_checkpoint_loading
from musetalk_session import frame_pipeline_scope, memoize_calls, transform_inference


def file_hash(path):
    digest = hashlib.sha1()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


class Engine:
    def __init__(self, options, folder, torch):
        self.options, self.folder, self.torch = options, Path(folder), torch
        self.reference_key = None
        self.preparations = 0
        self.landmarks = {}
        self.latents = {}
        self.masks = MaskCache()
        source = Path(options.repo) / "scripts/inference.py"
        arguments = ["--version", options.version, "--unet_model_path",
                     "models/musetalkV15/unet.pth" if options.version == "v15" else "models/musetalk/pytorch_model.bin",
                     "--unet_config", "models/musetalkV15/musetalk.json" if options.version == "v15" else "models/musetalk/musetalk.json"]
        if options.use_float16:
            arguments.append("--use_float16")
        sys.argv = ["scripts.inference", *arguments]
        self.namespace = {"__name__": "__main__", "__file__": str(source), "__package__": "scripts"}
        exec(compile(transform_inference(source.read_text(encoding="utf-8"), skip_entry=True), str(source), "exec"), self.namespace)
        self.base_args = self.namespace["args"]
        original_load = self.namespace["load_all_model"]
        def load_models(*args, **kwargs):
            models = original_load(*args, **kwargs)
            vae = models[0]
            original_encode = vae.get_latents_for_unet
            def encode(frame):
                key = (frame.shape, hashlib.sha1(frame.tobytes()).digest())
                if key not in self.latents:
                    self.latents[key] = original_encode(frame)
                return self.latents[key]
            vae.get_latents_for_unet = encode
            return models
        self.models = memoize_calls(load_models)
        self.namespace["load_all_model"] = self.models
        self.namespace["AudioProcessor"] = memoize_calls(self.namespace["AudioProcessor"])
        self.namespace["FaceParsing"] = memoize_calls(self.namespace["FaceParsing"])
        whisper = self.namespace["WhisperModel"]
        whisper.from_pretrained = staticmethod(memoize_calls(whisper.from_pretrained))
        original_landmarks = self.namespace["get_landmark_and_bbox"]
        def landmarks(images, bbox_shift):
            key = bbox_shift
            if key not in self.landmarks:
                self.landmarks[key] = original_landmarks(images, bbox_shift)
            return self.landmarks[key]
        self.namespace["get_landmark_and_bbox"] = landmarks

    def generate(self, message):
        ref, audio, output = (Path(message[key]).resolve() for key in ("ref", "audio", "out"))
        if not ref.is_file() or not audio.is_file():
            raise FileNotFoundError("参考素材或页面音频不存在")
        key = (file_hash(ref), ref.suffix.lower())
        if key != self.reference_key:
            self.landmarks.clear()
            self.latents.clear()
            self.masks.entries.clear()
            self.reference = prepare_reference(ref, self.folder / "reference", preferred_ffmpeg())
            self.reference_key = key
            self.preparations += 1
        started = time.perf_counter()
        with tempfile.TemporaryDirectory(prefix="page_", dir=self.folder) as directory:
            directory = Path(directory)
            staged_audio = directory / "audio.wav"
            shutil.copyfile(audio, staged_audio)
            config = directory / "task.yaml"
            config.write_text("task:\n  video_path: " + json.dumps(self.reference.as_posix()) +
                              "\n  audio_path: " + json.dumps(staged_audio.as_posix()) +
                              '\n  result_name: "lipsync.mp4"\n', encoding="utf-8")
            args = copy.copy(self.base_args)
            args.inference_config, args.result_dir = str(config), str(directory / "result")
            if self.options.batch_size:
                args.batch_size = self.options.batch_size
            else:
                free, total = self.torch.cuda.mem_get_info()
                available = free + self.torch.cuda.memory_reserved() - self.torch.cuda.memory_allocated()
                args.batch_size = choose_batch_size(total / 2**30, available / 2**30)
                if not self.options.use_float16:
                    args.batch_size = min(args.batch_size, 8)
            state = "复用模型" if self.models.values else "首次加载模型"
            print(f"[常驻 GPU] 页面批量 {args.batch_size}；{state}；参考准备 {self.preparations} 次", flush=True)
            arguments = ["--inference_config", str(config), "--result_dir", args.result_dir, "--version", args.version]
            with frame_pipeline_scope() as factory, accelerated_inference(arguments, mask_cache=self.masks):
                self.namespace["_new_frame_pipeline"] = factory
                from musetalk.utils import blending
                self.namespace["get_image"] = blending.get_image
                self.namespace["main"](args)
            result = directory / "result" / args.version / "lipsync.mp4"
            validate_video(result)
            output.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(result, output)
        return {"ok": True, "elapsed": round(time.perf_counter()-started, 3),
                "model_loads": len(self.models.values), "reference_preparations": self.preparations,
                "mask_computations": self.masks.misses}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True)
    parser.add_argument("--work-dir", required=True)
    parser.add_argument("--version", choices=("v1", "v15"), default="v15")
    parser.add_argument("--use-float16", action="store_true")
    parser.add_argument("--batch-size", type=int, default=0)
    options = parser.parse_args()
    os.chdir(options.repo)
    sys.path.insert(0, options.repo)
    Path(options.work_dir).mkdir(parents=True, exist_ok=True)
    protocol = sys.stdout
    with tempfile.TemporaryDirectory(prefix="session_", dir=options.work_dir) as directory:
        engine = None
        for line in sys.stdin:
            try:
                message = json.loads(line)
                if message.get("op") == "close":
                    return
                with redirect_stdout(sys.stderr):
                    import torch
                    if not torch.cuda.is_available():
                        raise RuntimeError("常驻 MuseTalk 需要 CUDA，请检查 GPU 环境")
                    torch.set_num_threads(min(4, torch.get_num_threads()))
                    checkpoints = [Path(options.repo) / "models/dwpose/dw-ll_ucoco_384.pth",
                                   Path(options.repo) / "models/face-parse-bisent/resnet18-5c106cde.pth"]
                    with trusted_checkpoint_loading(torch, checkpoints):
                        if engine is None:
                            print("[GPU] 初始化常驻模型，后续页面复用", flush=True)
                            engine = Engine(options, directory, torch)
                        response = engine.generate(message)
                print(json.dumps(response), file=protocol, flush=True)
            except Exception:
                print(json.dumps({"ok": False, "error": traceback.format_exc()[-7000:]}), file=protocol, flush=True)


if __name__ == "__main__":
    main()
