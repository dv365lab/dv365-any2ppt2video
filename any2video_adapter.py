"""Small integration boundary for any2video PPT-v3 producers.

Call convert_pptx(path, **options), or feed the CLI a JSON job with pptx/options.
All paths in a JSON job are relative to that JSON file.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import tempfile

import ppt2video

PATH_OPTIONS = {"output", "build", "intro", "outro", "bgm", "pron_map", "model_config", "avatar_ref", "avatar_output"}


def validate_options(options):
    """Reject ambiguous JSON/API values before any pipeline side effects."""
    if not isinstance(options, dict):
        raise ValueError("options 必须是对象")
    if set(options) & {"pptx", "list_voices"}:
        raise ValueError("options 不能包含 pptx 或 list_voices")
    normalized = ppt2video.pipeline_args(options)  # shared type/range validation, no I/O
    return {key: getattr(normalized, key) for key in options}


def load_job(path):
    path = Path(path).resolve()
    job = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(job, dict) or set(job) - {"pptx", "options"}:
        raise ValueError("任务只接受 pptx 和 options 字段")
    if not isinstance(job.get("pptx"), str) or not job["pptx"].strip():
        raise ValueError("任务必须指定 pptx 路径")
    options = validate_options(job.get("options", {}))
    config = dict(options, pptx=job["pptx"])
    for key in PATH_OPTIONS | {"pptx"}:
        if config.get(key):
            value = Path(config[key]).expanduser()
            config[key] = str((path.parent / value).resolve())
    if str(config.get("tts_cmd", "")).startswith("@"):
        config["tts_cmd"] = "@" + str((path.parent / Path(config["tts_cmd"][1:]).expanduser()).resolve())
    return config


def convert_pptx(pptx, **options):
    """Convert an existing PPTX through its selected Notes, video and avatar stages."""
    if not isinstance(pptx, (str, os.PathLike)) or not str(pptx).strip():
        raise ValueError("pptx 必须是非空的文件路径")
    return ppt2video.run_pipeline(dict(validate_options(options), pptx=str(pptx)))


def main(argv=None):
    parser = argparse.ArgumentParser(description="any2video PPT-v3 → ppt2video JSON 任务入口")
    parser.add_argument("job", type=Path)
    parser.add_argument("--result", type=Path, help="另存机器可读的结果 JSON")
    args = parser.parse_args(argv)
    config = load_job(args.job)
    if args.result:
        args.result = args.result.expanduser().resolve()
        if args.result.suffix.lower() != ".json":
            raise ValueError("--result 必须使用 .json 扩展名")
        protected = [args.job.resolve(), Path(config["pptx"])]
        protected.extend(Path(config[key]).resolve() for key in ("intro", "outro", "bgm", "pron_map", "model_config", "avatar_ref") if config.get(key))
        from authoring.settings import DEFAULT_CONFIG_PATH
        protected.append(DEFAULT_CONFIG_PATH.resolve())
        from pronunciation import DEFAULT_RULES_PATH
        protected.append(DEFAULT_RULES_PATH.resolve())
        if config.get("tts_cmd", "") and config["tts_cmd"].startswith("@"):
            protected.append(Path(config["tts_cmd"][1:]).resolve())
        build = Path(config.get("build") or Path(config["pptx"]).with_name(Path(config["pptx"]).stem + "_build"))
        protected.append(build.resolve() / "timeline.json")
        if any(args.result == p or (args.result.exists() and p.exists() and args.result.samefile(p)) for p in protected):
            raise ValueError("--result 不能覆盖任务文件、模型配置、输入素材或 timeline.json")
    result = ppt2video.run_pipeline(config)
    payload = json.dumps(result, ensure_ascii=False, indent=2, default=str)
    if args.result:
        args.result.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(prefix=".result-", suffix=".json", dir=args.result.parent)
        os.close(descriptor)
        temporary = Path(temporary)
        try:
            temporary.write_text(payload, encoding="utf-8")
            temporary.replace(args.result)
        finally:
            temporary.unlink(missing_ok=True)
    print(payload)


if __name__ == "__main__":
    main()
