"""Scoped compatibility launcher for the official MuseTalk DWPose/ResNet18 weights."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from contextlib import nullcontext
import os
from pathlib import Path
import runpy
import sys


@contextmanager
def trusted_checkpoint_loading(torch, checkpoints):
    """Legacy load only explicitly listed local files; restore on success or error."""
    trusted = {Path(p).resolve() for p in checkpoints}
    original = torch.load

    def scoped_load(f, *args, **kwargs):
        if isinstance(f, (str, os.PathLike)) and Path(f).resolve() in trusted:
            kwargs.setdefault("weights_only", False)
        return original(f, *args, **kwargs)

    torch.load = scoped_load
    try:
        yield
    finally:
        torch.load = original


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--trusted-checkpoint", action="append", default=[])
    parser.add_argument("arguments", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    sys.path.insert(0, str(Path.cwd()))
    import torch
    arguments = args.arguments[1:] if args.arguments[:1] == ["--"] else args.arguments
    if (Path.cwd() / "musetalk/utils/blending.py").is_file():
        from musetalk_fast import accelerated_inference, choose_batch_size
        if "--batch_size" not in arguments and torch.cuda.is_available():
            free, total = torch.cuda.mem_get_info()
            batch = choose_batch_size(total / 2**30, free / 2**30)
            if "--use_float16" not in arguments:
                batch = min(batch, 8)
            arguments += ["--batch_size", str(batch)]
            print(f"[GPU] {torch.cuda.get_device_name(0)}，推理批量 {batch}", flush=True)
        torch.set_num_threads(min(4, torch.get_num_threads()))
        acceleration = accelerated_inference(arguments)
    else:
        acceleration = nullcontext()
    sys.argv = ["scripts.inference", *arguments]
    if (Path.cwd() / "musetalk/utils/blending.py").is_file():
        from musetalk_session import frame_pipeline_scope, transform_inference
        source = Path.cwd() / "scripts/inference.py"
        tree = transform_inference(source.read_text(encoding="utf-8"))
        with trusted_checkpoint_loading(torch, args.trusted_checkpoint), frame_pipeline_scope() as factory, acceleration:
            namespace = {"__name__": "__main__", "__file__": str(source), "__package__": "scripts",
                         "_new_frame_pipeline": factory}
            exec(compile(tree, str(source), "exec"), namespace)
    else:
        with trusted_checkpoint_loading(torch, args.trusted_checkpoint), acceleration:
            runpy.run_module("scripts.inference", run_name="__main__", alter_sys=True)


if __name__ == "__main__":
    main()
