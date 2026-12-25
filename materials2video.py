"""Materials -> LLM outline -> template PPTX/Notes -> narrated video/avatar."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from avatar_pip import parse_position
from authoring.model_options import add_model_arguments, model_overrides, parse_notes_words
from tts_voices import TTS_BACKENDS

ROOT = Path(__file__).resolve().parent
DEFAULT_TEMPLATE = Path("F:/BaiduSyncdisk/自媒体素材/PPT模板/PPT-Template-XHS-CN-v5.pptx")
DEFAULT_LANDPPT = Path("F:/Projects/LandPPT")
DEFAULT_MASTER = Path("F:/Projects/ppt-master")


def parse_slide_count(value: str) -> int | None:
    if value.strip().lower() == "auto":
        return None
    try:
        count = int(value)
        if 1 <= count <= 100:
            return count
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("总页数应为 auto（按内容自动决定）或 1–100 的整数")


def build_parser():
    from authoring import __version__
    parser = argparse.ArgumentParser(description="资料 → 大模型大纲 → 模板 PPTX 与详细 Notes → 视频 / 数字人")
    parser.add_argument("--version", action="version", version=f"materials2video {__version__}")
    parser.add_argument("sources", nargs="+", help="TXT / MD / PDF / Word / PPTX / POTX / JPG / JPEG / PNG / BMP / WebP / GIF / TIFF，支持多文件")
    parser.add_argument("-o", "--output", help="指定 PPTX 名称；留空按大纲标题命名，重名自动编号")
    parser.add_argument("--output-dir", help="自动命名时的输出目录，默认项目 outputs")
    parser.add_argument("--result", help="成功后将真实产物路径写入指定 JSON（供桌面界面读取）")
    parser.add_argument("--visuals", choices=("auto", "off"), default="auto",
                        help="auto 按资料生成图文/示意图，并从 PDF 裁剪完整结构图、由视觉模型读图后配中文讲解；off 保留文字页")
    parser.add_argument("--template", default=str(DEFAULT_TEMPLATE), help=".pptx/.potx 模板，或 clean/dark 内置模板")
    parser.add_argument("--build", help="资料解析、大纲与逐页草稿工作目录")
    parser.add_argument("--stage", choices=("outline", "ppt", "video", "avatar"), default="video")
    parser.add_argument("--slides", type=parse_slide_count, default=10, metavar="N|auto",
                        help="新大纲总页数：整数固定页数，auto 按内容决定；默认 10，包含封面和结尾")
    parser.add_argument("--notes-words", type=parse_notes_words, default=300, metavar="N|auto",
                        help="每页目标口播字数，英文按词数；auto 按页内容自适应，默认 300")
    parser.add_argument("--topic", default="")
    parser.add_argument("--audience", default="")
    parser.add_argument("--requirements", default="", help="内容重点、风格等额外要求")
    parser.add_argument("--language", default="zh-CN")
    parser.add_argument("--english-only", action="store_true", help="生成全英文的可编辑 PPT 和详细 Notes")
    parser.add_argument("--outline", help="使用已经校对的大纲 JSON，不再生成大纲")
    parser.add_argument("--force", action="store_true", help="重新生成模型内容与视频音频")
    parser.add_argument("--max-source-chars", type=int, default=60000, help="正文与讲稿的模型资料预算；大纲按块完整读取")
    parser.add_argument("--analysis-depth", choices=('fast', 'normal', 'deep'), default='normal',
                        help="大纲分块大小：fast 1500、normal 3000（默认）、deep 4000 字符；长段重叠 200 字符")
    parser.add_argument("--outline-detail", choices=("detailed", "compact"), default="detailed",
                        help="讲解细度：detailed 详细教学（默认）；compact 简洁概览；指定总页数仍优先")
    parser.add_argument("--ocr", action=argparse.BooleanOptionalAction, default=True, help="自动识别图片与无正文的扫描 PDF")
    parser.add_argument("--tessdata", help="Tesseract 语言包目录，默认查找项目 .tools/tessdata")
    # Backward-compatible integration flags; not part of the product UI/defaults.
    parser.add_argument("--landppt-root", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--landppt-user-id", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--ppt-master-root", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--no-landppt", action="store_true", help=argparse.SUPPRESS)
    add_model_arguments(parser)
    parser.add_argument("--video-options", help="现有 ppt2video 参数的 JSON 对象；路径相对该文件")
    parser.add_argument("--video-output")
    parser.add_argument("--video-build")
    parser.add_argument("--render", choices=("powerpoint", "soffice"))
    parser.add_argument("--video-encoder", choices=("auto", "nvenc", "cpu"),
                        help="视频与数字人共用编码方式，默认自动优先 GPU")
    parser.add_argument("--cpu-threads", type=int, help="视频编码/滤镜的 CPU 线程数，默认 4，范围 1–32")
    parser.add_argument("--tts", choices=TTS_BACKENDS)
    parser.add_argument("--voice")
    parser.add_argument("--rate")
    parser.add_argument("--speech-speed", type=float, choices=(1.0, 1.1),
                        help="配音播放语速：1.0 标准（默认），1.1 快速；保留音高")
    parser.add_argument("--tts-workers", type=int)
    parser.add_argument("--tts-url")
    parser.add_argument("--tts-model")
    parser.add_argument("--tts-cmd")
    parser.add_argument("--tts-ext")
    parser.add_argument("--pron-map")
    parser.add_argument("--subtitles", action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument("--preset-vertical", action="store_true", default=None)
    parser.add_argument("--bgm")
    parser.add_argument("--intro")
    parser.add_argument("--outro")
    parser.add_argument("--size")
    parser.add_argument("--fps", type=int)
    parser.add_argument("--crf", type=int)
    parser.add_argument("--preset")
    parser.add_argument("--max-slides", type=int)
    parser.add_argument("--avatar-options", help="avatar_pip 参数 JSON 对象")
    parser.add_argument("--avatar-driver", choices=("musetalk", "static", "video", "cmd"))
    parser.add_argument("--avatar-ref")
    parser.add_argument("--avatar-video")
    parser.add_argument("--avatar-output")
    parser.add_argument("--avatar-shape", choices=("circle", "rounded", "rect"))
    parser.add_argument("--avatar-pos", type=parse_position, help="九宫格位置或横纵百分比，例如 75,20")
    parser.add_argument("--avatar-size")
    parser.add_argument("--avatar-idle")
    parser.add_argument("--avatar-cmd")
    parser.add_argument("--avatar-cwd")
    parser.add_argument("--verbose", action="store_true")
    return parser


def read_options(path, *, path_keys):
    if not path:
        return {}
    path = Path(path).expanduser().resolve()
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("参数文件必须是 JSON 对象")
    for key in path_keys:
        if data.get(key):
            data[key] = str((path.parent / Path(data[key]).expanduser()).resolve())
    for key in ("tts_cmd", "driver_cmd"):
        if isinstance(data.get(key), str) and data[key].startswith("@"):
            data[key] = "@" + str((path.parent / Path(data[key][1:]).expanduser()).resolve())
    return data


def workflow_options(args):
    output = Path(args.output).expanduser() if args.output else None
    template = 'clean' if args.english_only and args.template == str(DEFAULT_TEMPLATE) else args.template
    llm = model_overrides(args)
    video = read_options(args.video_options, path_keys={"output", "build", "intro", "outro", "bgm", "pron_map"})
    if set(video) & {"pptx", "list_voices"}:
        raise ValueError("video-options 不能指定 pptx 或 list_voices")
    for key in ("render", "tts", "voice", "rate", "speech_speed", "tts_workers", "tts_url", "tts_model", "tts_cmd", "tts_ext",
                "pron_map", "subtitles", "preset_vertical", "bgm", "intro", "outro", "size", "fps", "crf", "preset", "max_slides",
                "video_encoder", "cpu_threads"):
        value = getattr(args, key)
        if value is not None:
            video[key] = value
    if args.video_output:
        video["output"] = args.video_output
    if args.video_build:
        video["build"] = args.video_build
    if args.force:
        video["force"] = True
    if args.verbose:
        video["verbose"] = True
    avatar = read_options(args.avatar_options, path_keys={"output", "ref", "avatar_video", "idle", "driver_cwd",
                                                        "musetalk_root", "musetalk_python", "musetalk_work_dir"})
    for key in ("video_encoder", "cpu_threads"):
        value = getattr(args, key)
        if value is not None:
            avatar[key] = value
    for key, option in {"driver": "avatar_driver", "ref": "avatar_ref", "avatar_video": "avatar_video",
                        "output": "avatar_output", "shape": "avatar_shape", "pos": "avatar_pos",
                        "size": "avatar_size", "idle": "avatar_idle", "driver_cmd": "avatar_cmd",
                        "driver_cwd": "avatar_cwd"}.items():
        value = getattr(args, option)
        if value is not None:
            avatar[key] = value
    return dict(sources=args.sources, output=output, template=template, landppt_root=args.landppt_root,
                master_root=args.ppt_master_root, llm_overrides=llm,
                use_landppt=bool(args.landppt_root) and not args.no_landppt, model_config=args.model_config,
                user_id=args.landppt_user_id, slide_count=args.slides, notes_words=args.notes_words,
                topic=args.topic, audience=args.audience, requirements=args.requirements, language=args.language,
                stage=args.stage, work_dir=args.build, outline_file=args.outline, force=args.force, ocr=args.ocr,
                tessdata=args.tessdata, max_source_chars=args.max_source_chars, video_options=video, avatar_options=avatar,
                output_dir=args.output_dir, visuals=args.visuals, outline_detail=args.outline_detail,
                analysis_depth=args.analysis_depth, english_only=args.english_only)


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = build_parser().parse_args(argv)
    from authoring.workflow import run_workflow
    options = workflow_options(args)
    result_path = Path(args.result).expanduser().resolve() if args.result else None
    protected = [Path(p).expanduser().resolve() for p in args.sources]
    from authoring.settings import DEFAULT_CONFIG_PATH
    protected.append(Path(args.model_config or DEFAULT_CONFIG_PATH).expanduser().resolve())
    from pronunciation import DEFAULT_RULES_PATH
    protected.append(DEFAULT_RULES_PATH.resolve())
    if args.template not in ('clean', 'dark'):
        protected.append(Path(args.template).expanduser().resolve())
    protected.extend(Path(p).expanduser().resolve() for p in
                     (options['output'], options['video_options'].get('output'), options['avatar_options'].get('output')) if p)
    if result_path and result_path.suffix.lower() != '.json':
        raise ValueError('结果文件必须使用 .json 扩展名')
    if result_path and any(result_path == p or (result_path.exists() and p.exists() and result_path.samefile(p)) for p in protected):
        raise ValueError('结果 JSON 不能覆盖输入资料或模板')
    result = run_workflow(**options)
    if result_path:
        artifacts = [Path(result[key]).resolve() for key in ('pptx', 'video', 'avatar', 'outline', 'sources', 'slides', 'notes_review') if result.get(key)]
        if any(result_path == p or (result_path.exists() and p.exists() and result_path.samefile(p)) for p in artifacts):
            raise ValueError('结果 JSON 不能覆盖生成的 PPT、视频或校对产物')
        result_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = result_path.with_name(result_path.name + '.tmp')
        temporary.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding='utf-8')
        temporary.replace(result_path)
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    print('任务成功结束。产物：' + str(result.get('avatar') or result.get('video') or result.get('pptx') or result['outline']))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("任务已停止", file=sys.stderr)
        sys.exit(130)
    except Exception as error:
        print(f"错误: {error}", file=sys.stderr)
        sys.exit(1)
