"""Tk desktop front end; every task runs in a separate cancellable process."""
from __future__ import annotations

import os
import json
import math
from pathlib import Path
import queue
import subprocess
import sys
import threading
import tempfile
import time

from avatar_pip import split_cmd
from process_runtime import console_python
from tts_voices import default_voice, fetch_edge_voices, voice_id, voice_label, voice_labels, voice_options
from authoring.sources import SUPPORTED_EXTENSIONS, IMAGE_EXTENSIONS

ROOT = Path(__file__).resolve().parent
AVATAR_DRIVERS = {
    "对口型（MuseTalk）": "musetalk",
    "静态 / 待机": "static",
    "自定义口型命令": "cmd",
    "已有数字人视频": "video",
}
MATERIAL_STAGES = {"仅生成大纲（可编辑）": "outline", "生成 PPT 和详细备注（可编辑）": "ppt",
                   "生成 PPT 和配音视频": "video", "生成视频并添加对口型数字人": "avatar"}
CONVERT_STAGES = {"生成 PPT 和配音视频": "video", "生成 PPT 和配音视频并添加对口型数字人": "avatar"}
PPT_NOTES_MODES = {"模型生成/完善讲稿": "enhance", "仅补缺失讲稿": "missing", "保留原 Notes": "keep"}
MATERIAL_PAGE_MODES = {"指定页数": "fixed", "按内容自动决定": "auto"}
MATERIAL_NOTES_MODES = {"指定字数": "fixed", "按页内容自适应": "auto"}
MATERIAL_OUTLINE_DETAILS = {"详细教学": "detailed", "简洁概览": "compact"}
MATERIAL_AVATAR_POSITIONS = {"右下角": "br", "左下角": "bl", "右上角": "tr", "左上角": "tl"}
MATERIAL_AVATAR_SHAPES = {"圆形": "circle", "圆角矩形": "rounded", "矩形": "rect"}
MATERIAL_VISUALS = {"自动生成": "auto", "关闭": "off"}
VIDEO_ENCODERS = {"自动（优先 GPU）": "auto", "NVIDIA GPU": "nvenc", "CPU": "cpu"}
SPEECH_SPEEDS = {"标准语速（1.0 倍）": "1.0", "快速播放（1.1 倍）": "1.1"}
MATERIAL_SUFFIXES = set(SUPPORTED_EXTENSIONS)
DEFAULT_TEMPLATE = "F:/BaiduSyncdisk/自媒体素材/PPT模板/PPT-Template-XHS-CN-v5.pptx"


def build_outline_detail_control(parent, variable):
    """A real button whose menu selects the depth sent to the generator."""
    import tkinter as tk
    from tkinter import ttk
    text = tk.StringVar(parent, value=variable.get() + " ▾")
    button = ttk.Button(parent, textvariable=text)
    menu = tk.Menu(parent, tearoff=False)
    for label in MATERIAL_OUTLINE_DETAILS:
        menu.add_radiobutton(label=label, value=label, variable=variable)
    variable.trace_add("write", lambda *_: text.set(variable.get() + " ▾"))
    def show_menu():
        try:
            menu.tk_popup(button.winfo_rootx(), button.winfo_rooty() + button.winfo_height())
        finally:
            menu.grab_release()
    button.configure(command=show_menu)
    return button, menu


def material_sources(value):
    """One complete path per line; never shell-split paths containing spaces."""
    paths = value if isinstance(value, (list, tuple)) else str(value or "").splitlines()
    return list(dict.fromkeys(str(path).strip() for path in paths if str(path).strip()))


def material_stage(value):
    stage = MATERIAL_STAGES.get(value, "ppt" if value == "生成 PPT 和详细备注" else value or "video")
    if stage not in MATERIAL_STAGES.values():
        raise ValueError("请选择有效的资料生成阶段")
    return stage


def convert_stage(value):
    stage = CONVERT_STAGES.get(value, value or "video")
    if stage not in CONVERT_STAGES.values():
        raise ValueError("请选择有效的 PPT 出片阶段")
    return stage


def append_speech_speed_argument(command, values):
    speed = str(values.get("speech_speed", "")).strip()
    if speed:
        speed = SPEECH_SPEEDS.get(speed, speed)
        if speed not in SPEECH_SPEEDS.values():
            raise ValueError("请选择有效的播放语速")
        command += ["--speech-speed", speed]


def append_encoding_arguments(command, values):
    mode = str(values.get("video_encoder", "")).strip()
    if mode:
        mode = VIDEO_ENCODERS.get(mode, mode)
        if mode not in VIDEO_ENCODERS.values():
            raise ValueError("请选择有效的视频编码方式")
        command += ["--video-encoder", mode]
    threads = str(values.get("cpu_threads", "")).strip()
    if threads:
        try:
            if not 1 <= int(threads) <= 32:
                raise ValueError()
        except ValueError:
            raise ValueError("视频 CPU 线程数应为 1–32 的整数") from None
        command += ["--cpu-threads", threads]


def material_page_mode(value):
    mode = MATERIAL_PAGE_MODES.get(value, value or "fixed")
    if mode not in MATERIAL_PAGE_MODES.values():
        raise ValueError("请选择有效的页数模式")
    return mode


def material_notes_mode(value):
    mode = MATERIAL_NOTES_MODES.get(value, value or "fixed")
    if mode not in MATERIAL_NOTES_MODES.values():
        raise ValueError("请选择有效的讲稿长度模式")
    return mode


def material_environment(values, environ=None):
    """Only a newly typed override is sent in the child environment, never argv."""
    child_env = dict(os.environ if environ is None else environ)
    secret = str(values.get("api_key", "")).strip()
    if secret:
        child_env["PPT_LLM_API_KEY"] = secret
    return child_env


def material_model_overrides(values):
    """Explicit form fields override the independent saved profile for this run."""
    overrides = {}
    for key in ("provider", "model", "base_url", "api_key", "api_key_env"):
        value = str(values.get(key, "")).strip()
        if value:
            overrides[key] = value
    for key, dest, cast, minimum, maximum, caption in (
        ("max_tokens", "max_tokens", int, 256, 200000, "输出 Token 上限"),
        ("temperature", "temperature", float, 0, 2, "温度"),
        ("model_timeout", "timeout", float, 1, 3600, "模型超时秒数"),
    ):
        value = str(values.get(key, "")).strip()
        if value:
            try:
                parsed = cast(value)
                if not math.isfinite(parsed) or not minimum <= parsed <= maximum:
                    raise ValueError()
            except (ValueError, TypeError):
                raise ValueError(f"{caption}应在 {minimum}–{maximum} 之间") from None
            overrides[dest] = parsed
    mode = values.get("responses", "继承配置")
    if mode in (True, "Responses"):
        overrides["use_responses_api"] = True
    elif mode in (False, "Chat Completions"):
        overrides["use_responses_api"] = False
    json_mode = values.get("json_mode", "继承配置")
    if json_mode in (True, "开启"):
        overrides["json_mode"] = True
    elif json_mode in (False, "关闭"):
        overrides["json_mode"] = False
    reasoning = values.get("reasoning", "继承配置")
    if reasoning in (True, "开启"):
        overrides["enable_reasoning"] = True
    elif reasoning in (False, "关闭"):
        overrides["enable_reasoning"] = False
    effort = str(values.get("reasoning_effort", "")).strip()
    if effort and effort != "继承配置":
        if effort not in {"minimal", "low", "medium", "high"}:
            raise ValueError("请选择有效的推理强度")
        overrides["reasoning_effort"] = effort
    return overrides


def append_model_arguments(command, values):
    overrides = material_model_overrides(values)
    for key, flag in (("model_config", "model-config"), ("provider", "provider"), ("model", "model"),
                      ("base_url", "base-url"), ("max_tokens", "max-tokens"),
                      ("temperature", "temperature"), ("model_timeout", "model-timeout")):
        value = str(values.get(key, "")).strip()
        if value:
            command += ["--" + flag, value]
    for key, flag in (("use_responses_api", "responses"), ("enable_reasoning", "reasoning"), ("json_mode", "json-mode")):
        if key in overrides:
            command.append("--" + ("" if overrides[key] else "no-") + flag)
    if "reasoning_effort" in overrides:
        command += ["--reasoning-effort", overrides["reasoning_effort"]]
    key_env = "PPT_LLM_API_KEY" if str(values.get("api_key", "")).strip() else str(values.get("api_key_env", "")).strip()
    if key_env:
        if not key_env.isascii() or not key_env.replace("_", "A").isalnum() or key_env[0].isdigit():
            raise ValueError("API Key 环境变量名应由字母、数字和下划线组成，不能以数字开头")
        command += ["--api-key-env", key_env]


def result_artifacts(result):
    """List verified output files from the actual completed result, not guessed names."""
    artifacts, seen = [], set()
    merged = {**dict(result.get("video_result") or {}), **result}
    for key, label in (("pptx", "PPT"), ("video", "配音视频"), ("avatar", "数字人视频"),
                       ("outline", "PPT 大纲"), ("notes_review", "讲稿校对表"),
                       ("review", "讲稿校对表"), ("srt", "字幕")):
        value = merged.get(key)
        if not isinstance(value, str) or not value:
            continue
        path = Path(value).expanduser()
        path = (ROOT / path).resolve() if not path.is_absolute() else path.resolve()
        if path.is_file() and str(path) not in seen:
            artifacts.append({"label": label, "path": str(path), "key": key})
            seen.add(str(path))
    return artifacts


def load_task_result(context):
    """Read only this run's result; materials results arrive via a unique CLI file."""
    mode = context["mode"]
    if mode == "materials":
        path = Path(context["result_file"])
        if not path.is_file():
            raise ValueError("任务已结束，但未收到本次产物结果文件，请检查日志")
        result = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(result, dict) or result.get("status") != "complete":
            raise ValueError("任务结果未标记完成，不能将失败任务视为成功")
        required = {"outline": ["outline"], "ppt": ["pptx"], "video": ["pptx", "video"],
                    "avatar": ["pptx", "video", "avatar"]}.get(result.get("stage"))
        if required is None:
            raise ValueError("任务结果缺少有效的生成阶段")
        for key in required:
            if not isinstance(result.get(key), str) or not Path(result[key]).is_file():
                raise ValueError(f"完成结果中的产物不存在：{key}")
        return result
    if mode == "convert":
        from ppt2video import build_parser
        args = build_parser().parse_args(context["command"][3:])
        source = (ROOT / args.pptx).resolve()
        build = (ROOT / args.build).resolve() if args.build else source.with_name(source.stem + "_build")
        path = build / "result.json"
        fresh_result = path.is_file() and path.stat().st_mtime >= context["started_at"] - 2
        if fresh_result:
            result = json.loads(path.read_text(encoding="utf-8-sig"))
            if not isinstance(result, dict) or result.get("status", "complete") != "complete":
                raise ValueError("任务结果尚未完成，请检查日志")
            if args.dry_run:
                result.update(status="complete", stage="review", notes_review=result.get("review", str(build / "notes_review.md")))
                required = Path(result["notes_review"])
            elif getattr(args, "stage", "video") == "avatar":
                if result.get("status") != "complete" or result.get("stage") != "avatar":
                    raise ValueError("数字人阶段尚未完成，不能将主视频视为最终成片")
                for key in ("pptx", "video", "avatar"):
                    if not isinstance(result.get(key), str) or not Path(result[key]).is_file():
                        raise ValueError(f"数字人完成结果中的产物不存在：{key}")
                return result
            else:
                result.update(status="complete", stage="video", video=result.get("output", ""))
                required = Path(result["video"])
        elif args.dry_run:
            result = {"status": "complete", "stage": "review", "notes_review": str(build / "notes_review.md")}
            required = Path(result["notes_review"])
        else:
            raise ValueError("没有找到本次视频结果文件")
    else:
        from avatar_pip import build_parser
        args = build_parser().parse_args(context["command"][3:])
        source = (ROOT / args.video).resolve()
        required = (ROOT / args.output).resolve() if args.output else source.with_name(source.stem + "_avatar.mp4")
        result = {"status": "complete", "stage": "avatar", "avatar": str(required)}
    if not required.is_file() or required.stat().st_mtime < context["started_at"] - 2:
        raise ValueError("任务退出正常，但未找到本次生成的产物，请检查日志")
    return result


def make_material_command(values, advanced=""):
    sources = material_sources(values.get("input", ""))
    if not sources:
        raise ValueError("请选择至少一份输入资料")
    if any(Path(path).suffix.lower() not in MATERIAL_SUFFIXES for path in sources):
        raise ValueError("输入资料支持 TXT、Markdown、PDF、Word、PPTX 和 JPG/PNG/BMP/WebP/GIF/TIFF 图片")
    command = [console_python(), "-u", str(ROOT / "materials2video.py"), *sources]
    mapping = {"output": "output", "template": "template", "build": "build", "outline": "outline",
               "topic": "topic", "audience": "audience",
               "requirements": "requirements", "render": "render", "tts": "tts"}
    stage = material_stage(values.get("stage"))
    command += ["--stage", stage]
    page_mode = material_page_mode(values.get("slides_mode"))
    count = "auto" if page_mode == "auto" else str(values.get("slides", "")).strip()
    if count:
        command += ["--slides", count]
    if values.get("outline_detail"):
        detail = MATERIAL_OUTLINE_DETAILS.get(values["outline_detail"], values["outline_detail"])
        if detail not in MATERIAL_OUTLINE_DETAILS.values():
            raise ValueError("请选择有效的讲解细度")
        command += ["--outline-detail", detail]
    notes_mode = material_notes_mode(values.get("notes_mode"))
    notes_count = "auto" if notes_mode == "auto" else str(values.get("notes_words", "")).strip()
    if notes_count:
        command += ["--notes-words", notes_count]
    for key, option in mapping.items():
        value = str(values.get(key, "")).strip()
        if value:
            command += ["--" + option, value]
    if "voice" in values:
        selected = voice_id(values.get("tts", "edge"), values["voice"])
        if selected or values.get("tts") == "cmd":
            command += ["--voice", selected]
    if values.get("visuals"):
        visuals = MATERIAL_VISUALS.get(values["visuals"], values["visuals"])
        if visuals not in MATERIAL_VISUALS.values():
            raise ValueError("请选择有效的图文示意图模式")
        command += ["--visuals", visuals]
    command.append("--ocr" if values.get("ocr", True) else "--no-ocr")
    if stage == "avatar":
        ref = str(values.get("avatar_ref", "")).strip()
        if not ref:
            raise ValueError("生成对口型数字人视频时，请选择人物参考照片或视频")
        command += ["--avatar-ref", ref, "--avatar-driver", "musetalk"]
        for key, choices in (("avatar_pos", MATERIAL_AVATAR_POSITIONS), ("avatar_shape", MATERIAL_AVATAR_SHAPES)):
            value = str(values.get(key, "")).strip()
            if value:
                value = choices.get(value, value)
                if value not in choices.values():
                    raise ValueError("请选择有效的数字人位置与形状")
                command += ["--" + key.replace("_", "-"), value]
        if str(values.get("avatar_size", "")).strip():
            command += ["--avatar-size", str(values["avatar_size"]).strip()]
    append_encoding_arguments(command, values)
    append_speech_speed_argument(command, values)
    extra = split_cmd(advanced)
    if any(token == "--api-key" or token.startswith("--api-key=") for token in extra):
        raise ValueError("API Key 请填在密码框或使用 --api-key-env，不能放入高级参数")
    command.extend(extra)
    append_model_arguments(command, values)
    return command


def avatar_driver(value):
    value = value or "musetalk"
    driver = AVATAR_DRIVERS.get(value, value)
    if driver not in AVATAR_DRIVERS.values():
        raise ValueError("请选择有效的数字人驱动")
    return driver


def make_command(mode, values, advanced=""):
    if mode == "materials":
        return make_material_command(values, advanced)
    source = str(values.get("input", "")).strip()
    if not source:
        raise ValueError("请选择输入文件")
    script = "ppt2video.py" if mode == "convert" else "avatar_pip.py"
    command = [console_python(), "-u", str(ROOT / script), source]
    mapping = {"output": "output", "build": "build"}
    if mode == "convert":
        stage = convert_stage(values.get("stage"))
        if values.get("stage"):
            command += ["--stage", stage]
        if stage == "avatar" and not (values.get("dry_run") or "--dry-run" in split_cmd(advanced)):
            reference = str(values.get("avatar_ref", "")).strip()
            if not reference:
                raise ValueError("请为对口型数字人选择参考照片或视频")
            command += ["--avatar-ref", reference]
            for key, choices in (("avatar_pos", MATERIAL_AVATAR_POSITIONS), ("avatar_shape", MATERIAL_AVATAR_SHAPES)):
                value = str(values.get(key, "")).strip()
                if value:
                    selected = choices.get(value, value)
                    if selected not in choices.values():
                        raise ValueError("请选择有效的数字人位置或形状")
                    command += ["--" + key.replace('_', '-'), selected]
            size = str(values.get("avatar_size", "")).strip()
            if size:
                try:
                    ratio = float(size)
                    if not math.isfinite(ratio) or not 0 < ratio < 1:
                        raise ValueError()
                except ValueError:
                    raise ValueError("数字人宽度比例应大于 0、小于 1，例如 0.22") from None
                command += ["--avatar-size", size]
        mapping.update(render="render", tts="tts", workers="tts-workers",
                       bgm="bgm", intro="intro", outro="outro", pron_map="pron-map")
        switches = {"subtitles": "subtitles", "vertical": "preset-vertical", "dry_run": "dry-run"}
    elif mode == "avatar":
        driver = avatar_driver(values.get("driver"))
        command += ["--driver", driver]
        mapping.update(shape="shape", pos="pos", size="size")
        if driver == "video":
            mapping.update(avatar_video="avatar-video")
        else:
            mapping.update(ref="ref", idle="idle")
        if driver == "cmd":
            mapping.update(driver_cmd="driver-cmd", driver_cwd="driver-cwd")
        switches = {}
    else:
        raise ValueError("未知任务类型")
    for key, option in mapping.items():
        value = str(values.get(key, "")).strip()
        if value:
            command += ["--" + option, value]
    for key, option in switches.items():
        if values.get(key):
            command.append("--" + option)
    append_encoding_arguments(command, values)
    if mode == "convert":
        append_speech_speed_argument(command, values)
    command.extend(split_cmd(advanced))
    if mode == "convert":
        if any(token == "--api-key" or token.startswith("--api-key=") for token in split_cmd(advanced)):
            raise ValueError("API Key 请填在密码框或使用 --api-key-env，不能放入高级参数")
        if "voice" in values:
            selected = voice_id(values.get("tts", "edge"), values["voice"])
            if selected or values.get("tts") == "cmd":
                command += ["--voice", selected]
        if values.get("notes_mode"):
            notes_mode = PPT_NOTES_MODES.get(values["notes_mode"], values["notes_mode"])
            if notes_mode not in PPT_NOTES_MODES.values():
                raise ValueError("请选择有效的讲稿处理方式")
            command += ["--notes-mode", notes_mode]
            if notes_mode != "keep":
                if str(values.get("notes_words", "")).strip():
                    command += ["--notes-words", str(values["notes_words"]).strip()]
                append_model_arguments(command, values)
    return command


class DesktopApp:
    def __init__(self, window):
        import tkinter as tk
        from tkinter import ttk
        self.tk, self.ttk, self.window = tk, ttk, window
        self.process = None
        self.thread = None
        self.cancel_event = threading.Event()
        self.process_lock = threading.Lock()
        self.terminating = False
        self.task_id = 0
        self.closed = False
        self.events = queue.Queue()
        self.fields = {}
        self.avatar_rows = {}
        self.convert_avatar_rows = {}
        self.last_result = None
        self.task_result = None
        self.task_result_error = ""
        self.task_context = None
        self.result_temp = None
        self.model_dialog = None
        self.completion_window = None
        self.model_busy = False
        self.model_buttons = []
        self.pron_rules_buttons = {}
        self.voice_widgets, self.voice_buttons, self.voice_backends, self.voice_status = {}, {}, {}, {}
        self.edge_voice_catalog = None
        self.voice_refreshing = False
        self.init_model_fields()
        window.title("PPT 转讲解视频")
        window.geometry("920x840")
        window.minsize(760, 700)
        shell = ttk.Frame(window, padding=14)
        shell.pack(fill="both", expand=True)
        ttk.Label(shell, text="PPT 转讲解视频", font=("Microsoft YaHei UI", 18, "bold")).pack(anchor="w")
        ttk.Label(shell, text="先校对备注，再生成视频。配音、字幕与数字人均可独立重跑。").pack(anchor="w", pady=(4, 12))
        self.tabs = ttk.Notebook(shell)
        self.tabs.pack(fill="x")
        for mode, label in [("convert", "PPT 转视频"), ("avatar", "数字人画中画")]:
            container = ttk.Frame(self.tabs)
            self.tabs.add(container, text=label)
            if mode == "convert":
                header = ttk.Frame(container, padding=(12, 8))
                header.pack(fill="x")
                header.columnconfigure(1, weight=1)
                self.convert_model_button = ttk.Button(header, text="大模型配置…", command=self.open_model_settings)
                self.convert_model_button.grid(row=0, column=0, sticky="w", padx=(0, 12))
                self.pron_rules_buttons["convert"] = ttk.Button(header, text="配音读法规则…", command=self.open_pron_rules)
                self.pron_rules_buttons["convert"].grid(row=0, column=2, sticky="e", padx=(12, 0))
                ttk.Label(header, textvariable=self.material_model_info, foreground="#4b5563", wraplength=650).grid(
                    row=0, column=1, sticky="w")
                canvas = self.convert_canvas = tk.Canvas(container, height=420, highlightthickness=0)
                scrollbar = ttk.Scrollbar(container, orient="vertical", command=canvas.yview)
                canvas.configure(yscrollcommand=scrollbar.set)
                scrollbar.pack(side="right", fill="y")
                canvas.pack(fill="both", expand=True)
                panel = ttk.Frame(canvas, padding=12)
                item = canvas.create_window((0, 0), window=panel, anchor="nw")
                panel.bind("<Configure>", lambda _, c=canvas: c.configure(scrollregion=c.bbox("all")))
                canvas.bind("<Configure>", lambda event, c=canvas, i=item: c.itemconfigure(i, width=event.width))
                canvas.bind("<MouseWheel>", lambda event, c=canvas: c.yview_scroll(-int(event.delta / 120), "units"))
            else:
                panel = ttk.Frame(container, padding=12)
                panel.pack(fill="x")
            panel.columnconfigure(1, weight=1)
            self.fields[mode] = {}
            row = 0
            def field(key, caption, default="", choices=None, browse=None, editable=False):
                nonlocal row
                variable = tk.StringVar(value=default)
                self.fields[mode][key] = variable
                label_widget = ttk.Label(panel, text=caption, width=16)
                label_widget.grid(row=row, column=0, sticky="w", pady=3)
                widget = ttk.Combobox(panel, textvariable=variable, values=choices, state="normal" if editable else "readonly") if choices else ttk.Entry(panel, textvariable=variable)
                widget.grid(row=row, column=1, sticky="ew", padx=(0, 8), pady=3)
                row_widgets = [label_widget, widget]
                if browse:
                    button = ttk.Button(panel, text="选择…", command=lambda v=variable, b=browse: self.browse(v, b))
                    button.grid(row=row, column=2)
                    row_widgets.append(button)
                if mode == "avatar":
                    self.avatar_rows[key] = row_widgets
                elif mode == "convert" and key.startswith("avatar_"):
                    self.convert_avatar_rows[key] = row_widgets
                if key == "voice":
                    self.voice_widgets[mode] = widget
                    self.voice_buttons[mode] = ttk.Button(panel, text="刷新音色", command=lambda current=mode: self.refresh_voices(current))
                    self.voice_buttons[mode].grid(row=row, column=2)
                row += 1
            field("input", "输入文件", browse="pptx" if mode == "convert" else "video")
            if mode == "convert":
                field("stage", "生成到哪一步", "生成 PPT 和配音视频", list(CONVERT_STAGES))
            field("output", "配音视频 MP4" if mode == "convert" else "输出 MP4", browse="save")
            field("build", "中间文件目录", browse="dir")
            field("video_encoder", "视频编码", "自动（优先 GPU）", list(VIDEO_ENCODERS))
            field("cpu_threads", "视频 CPU 线程", "4", ["2", "4", "8"], editable=True)
            if mode == "convert":
                self.fields[mode].update(self.model_fields)
                field("avatar_ref", "数字人参考素材", browse="any")
                field("avatar_pos", "数字人位置", "右下角", list(MATERIAL_AVATAR_POSITIONS))
                field("avatar_size", "数字人宽度比例", "0.22")
                field("avatar_shape", "数字人形状", "圆形", list(MATERIAL_AVATAR_SHAPES))
                self.convert_hint = tk.StringVar()
                ttk.Label(panel, textvariable=self.convert_hint, wraplength=650, foreground="#4b5563").grid(
                    row=row, column=0, columnspan=3, sticky="w", pady=(4, 8))
                row += 1
                field("notes_mode", "讲稿处理", "模型生成/完善讲稿", list(PPT_NOTES_MODES))
                field("notes_words", "每页讲稿字数", "auto", ["auto", "180", "300", "500", "800"], editable=True)
                ttk.Button(panel, text="编辑逐页备注…", command=self.edit_input_notes).grid(row=row, column=1, sticky="w", pady=3)
                row += 1
                field("render", "渲染方式", "powerpoint" if os.name == "nt" else "soffice", ["powerpoint", "soffice"])
                field("tts", "配音后端", "edge", ["edge", "openai", "cmd", "azure"])
                field("speech_speed", "播放语速", "标准语速（1.0 倍）", list(SPEECH_SPEEDS))
                field("voice", "音色（可自定义）", voice_label("edge", default_voice("edge")), voice_labels("edge"), editable=True)
                self.voice_status[mode] = tk.StringVar(value="常用音色；可刷新在线列表或填写自定义 ID。")
                ttk.Label(panel, textvariable=self.voice_status[mode], foreground="#4b5563", wraplength=600).grid(
                    row=row, column=1, columnspan=2, sticky="w")
                row += 1
                self.fields[mode]["tts"].trace_add("write", lambda *_: self.update_voice_backend("convert"))
                self.voice_backends[mode] = "edge"
                field("workers", "并发配音数", "1", ["1", "2", "4", "8"])
                field("pron_map", "术语表 JSON", browse="json")
                field("bgm", "背景音乐", browse="audio")
                field("intro", "片头视频", browse="video")
                field("outro", "片尾视频", browse="video")
                options = ttk.Frame(panel)
                options.grid(row=row, column=1, sticky="w", pady=6)
                for key, caption, default in [("subtitles", "烧录字幕", True), ("vertical", "竖屏", False), ("dry_run", "仅校对备注", False)]:
                    var = tk.BooleanVar(value=default)
                    self.fields[mode][key] = var
                    ttk.Checkbutton(options, text=caption, variable=var).pack(side="left", padx=(0, 14))
                self.fields[mode]["stage"].trace_add("write", lambda *_: self.update_convert_mode())
                self.fields[mode]["dry_run"].trace_add("write", lambda *_: self.update_convert_mode())
                self.update_convert_mode()
            else:
                field("driver", "驱动类型", "对口型（MuseTalk）", list(AVATAR_DRIVERS))
                field("ref", "参考照片 / 视频", browse="any")
                field("driver_cmd", "驱动命令 / @文件")
                field("driver_cwd", "驱动工作目录", browse="dir")
                field("avatar_video", "整段数字人视频", browse="video")
                field("idle", "待机视频", browse="video")
                field("shape", "小窗形状", "circle", ["circle", "rounded", "rect"])
                field("pos", "默认位置", "br", ["br", "bl", "tr", "tl"])
                field("size", "小窗宽度比例", "0.22")
                self.avatar_hint = tk.StringVar()
                ttk.Label(panel, textvariable=self.avatar_hint, wraplength=660, foreground="#4b5563").grid(
                    row=row, column=0, columnspan=3, sticky="w", pady=(8, 0))
                self.fields["avatar"]["driver"].trace_add("write", lambda *_: self.update_avatar_mode())
                self.update_avatar_mode()
        self.build_materials_tab()
        ttk.Label(shell, text='高级参数（按命令行格式；含空格路径用双引号；支持全部 CLI 参数）').pack(anchor="w", pady=(10, 4))
        self.advanced = tk.StringVar()
        ttk.Entry(shell, textvariable=self.advanced).pack(fill="x")
        buttons = ttk.Frame(shell)
        buttons.pack(fill="x", pady=10)
        self.start_button = ttk.Button(buttons, text="开始任务", command=self.start)
        self.start_button.pack(side="left")
        self.stop_button = ttk.Button(buttons, text="停止", command=self.stop, state="disabled")
        self.stop_button.pack(side="left", padx=8)
        ttk.Button(buttons, text="查看参数说明", command=self.show_help).pack(side="left")
        ttk.Button(buttons, text="打开输出目录", command=self.open_output).pack(side="left", padx=8)
        self.import_button = ttk.Button(buttons, text="导入项目成品", command=self.import_master)
        self.import_button.pack(side="left")
        self.result_button = ttk.Button(buttons, text="查看结果", command=lambda: self.show_result_window(self.last_result), state="disabled")
        self.result_button.pack(side="left", padx=8)
        self.status = tk.StringVar(value="就绪")
        ttk.Label(buttons, textvariable=self.status).pack(side="right")
        from tkinter.scrolledtext import ScrolledText
        self.log = ScrolledText(shell, height=10, font=("Consolas", 10), state="disabled")
        self.log.pack(fill="both", expand=True)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.window.after(100, self.poll)

    def mode(self):
        return ("convert", "avatar", "materials")[self.tabs.index(self.tabs.select())]

    def init_model_fields(self):
        from authoring.settings import DEFAULT_CONFIG_PATH, load_public_settings
        self.material_model_info = self.tk.StringVar()
        self.model_action_status = self.tk.StringVar()
        try:
            public = load_public_settings()
        except (ValueError, RuntimeError, OSError):
            public = {"config_path": str(DEFAULT_CONFIG_PATH), "provider": "openai", "model": ""}
        self.model_public_settings = public
        defaults = {"provider": "openai", "model": "", "base_url": "", "max_tokens": "",
                    "temperature": "", "model_timeout": "", "api_key_env": "", "api_key": "",
                    "model_config": str(DEFAULT_CONFIG_PATH), "responses": "Chat Completions",
                    "reasoning": "关闭", "reasoning_effort": "medium", "json_mode": "开启"}
        self.model_fields = {key: self.tk.StringVar(value=value) for key, value in defaults.items()}
        self.apply_public_model_settings(public)

    def apply_public_model_settings(self, public):
        self.model_public_settings = public
        mapping = {"model_config": "config_path", "model_timeout": "timeout"}
        for key, variable in self.model_fields.items():
            source = mapping.get(key, key)
            if key not in ("api_key", "responses", "reasoning", "json_mode") and source in public:
                variable.set(str(public[source]))
        self.model_fields["api_key"].set("")
        self.model_fields["responses"].set("Responses" if public.get("use_responses_api") else "Chat Completions")
        self.model_fields["reasoning"].set("开启" if public.get("enable_reasoning") else "关闭")
        self.model_fields["json_mode"].set("开启" if public.get("json_mode") else "关闭")
        self.refresh_material_model_info()

    def build_materials_tab(self):
        tk, ttk = self.tk, self.ttk
        frame = ttk.Frame(self.tabs)
        self.tabs.add(frame, text="资料生成 PPT / 视频")
        values = self.fields["materials"] = dict(self.model_fields)
        header = self.material_model_panel = ttk.Frame(frame, padding=(12, 8))
        header.pack(side="top", fill="x")
        controls = ttk.Frame(header)
        controls.pack(fill="x")
        self.model_config_button = ttk.Button(controls, text="大模型配置…", width=18, command=self.open_model_settings)
        self.model_config_button.pack(side="left")
        self.pron_rules_buttons["materials"] = ttk.Button(controls, text="配音读法规则…", command=self.open_pron_rules)
        self.pron_rules_buttons["materials"].pack(side="left", padx=(10, 0))
        ttk.Label(controls, text="与“PPT 转视频”共用本项目已保存的模型配置").pack(side="left", padx=12)
        ttk.Label(header, textvariable=self.material_model_info, foreground="#4b5563", wraplength=780).pack(
            anchor="w", pady=(5, 0))
        canvas = tk.Canvas(frame, height=390, highlightthickness=0)
        scroll = ttk.Scrollbar(frame, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        panel = ttk.Frame(canvas, padding=12)
        panel.columnconfigure(1, weight=1)
        interior = canvas.create_window((0, 0), window=panel, anchor="nw")
        panel.bind("<Configure>", lambda _: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda event: canvas.itemconfigure(interior, width=event.width))
        def wheel(event):
            canvas.yview_scroll(-int(event.delta / 120), "units")
        # Bind locally, avoiding global mouse-wheel changes in existing tabs.
        canvas.bind("<MouseWheel>", wheel)
        panel.bind("<MouseWheel>", wheel)
        self.material_canvas = canvas
        values["input"] = tk.StringVar()
        ttk.Label(panel, text="输入资料（可多选）", width=18).grid(row=0, column=0, sticky="nw", pady=3)
        self.material_list = tk.Listbox(panel, height=3, selectmode="extended", exportselection=False)
        self.material_list.grid(row=0, column=1, sticky="ew", padx=(0, 8), pady=3)
        source_buttons = ttk.Frame(panel)
        source_buttons.grid(row=0, column=2, sticky="n")
        ttk.Button(source_buttons, text="添加…", command=self.add_material_sources).pack()
        ttk.Button(source_buttons, text="移除", command=self.remove_material_sources).pack(pady=(4, 0))
        values["input"].trace_add("write", lambda *_: self.refresh_material_sources())
        row = 1
        self.material_rows = {}

        def field(key, caption, default="", choices=None, browse=None, target=None, target_row=None, secret=False):
            nonlocal row
            parent = target or panel
            position = row if target_row is None else target_row
            variable = tk.StringVar(value=default)
            values[key] = variable
            label = ttk.Label(parent, text=caption, width=18)
            label.grid(row=position, column=0, sticky="w", pady=3)
            widget = ttk.Combobox(parent, textvariable=variable, values=choices, state="normal" if key == "voice" else "readonly") if choices else ttk.Entry(parent, textvariable=variable, show="●" if secret else "")
            widget.grid(row=position, column=1, sticky="ew", padx=(0, 8), pady=3)
            widgets = [label, widget]
            if browse:
                button = ttk.Button(parent, text="选择…", command=lambda: self.browse(variable, browse))
                button.grid(row=position, column=2)
                widgets.append(button)
            self.material_rows[key] = widgets
            if key == "voice":
                self.voice_widgets["materials"] = widget
                button = self.voice_buttons["materials"] = ttk.Button(parent, text="刷新音色", command=lambda: self.refresh_voices("materials"))
                button.grid(row=position, column=2)
            if target_row is None:
                row += 1

        field("output", "输出 PPTX", browse="save_pptx")
        ttk.Label(panel, text="留空按大纲标题自动命名，重名自动编号", foreground="#4b5563").grid(
            row=row, column=1, sticky="w", pady=(0, 4))
        row += 1
        field("stage", "生成到哪一步", "生成 PPT 和配音视频", list(MATERIAL_STAGES))
        field("tts", "配音后端", "edge", ["edge", "openai", "cmd", "azure"])
        field("speech_speed", "播放语速", "标准语速（1.0 倍）", list(SPEECH_SPEEDS))
        field("voice", "配音音色（可自定义）", voice_label("edge", default_voice("edge")), voice_labels("edge"))
        self.voice_status["materials"] = tk.StringVar(value="常用音色；可刷新在线列表或填写自定义 ID。")
        ttk.Label(panel, textvariable=self.voice_status["materials"], foreground="#4b5563", wraplength=600).grid(
            row=row, column=1, columnspan=2, sticky="w")
        row += 1
        self.voice_backends["materials"] = "edge"
        values["tts"].trace_add("write", lambda *_: self.update_voice_backend("materials"))
        field("avatar_ref", "数字人参考素材", browse="any")
        field("avatar_pos", "数字人位置", "右下角", list(MATERIAL_AVATAR_POSITIONS))
        field("avatar_size", "数字人宽度比例", "0.22")
        field("avatar_shape", "数字人形状", "圆形", list(MATERIAL_AVATAR_SHAPES))
        field("topic", "PPT 主题（可留空）")
        field("slides_mode", "页数模式", "按内容自动决定", list(MATERIAL_PAGE_MODES))
        field("slides", "总页数", "10")
        values["outline_detail"] = tk.StringVar(value="详细教学")
        detail_label = ttk.Label(panel, text="讲解细度", width=18)
        detail_label.grid(row=row, column=0, sticky="w", pady=3)
        self.material_detail_button, self.material_detail_menu = build_outline_detail_control(panel, values["outline_detail"])
        self.material_detail_button.grid(row=row, column=1, sticky="w", pady=3)
        row += 1
        field("notes_mode", "讲稿长度模式", "指定字数", list(MATERIAL_NOTES_MODES))
        field("notes_words", "每页讲稿字数", "300")
        field("visuals", "图文示意图", "自动生成", list(MATERIAL_VISUALS))
        field("template", "PPT 模板", DEFAULT_TEMPLATE, browse="template")
        self.material_hint = tk.StringVar()
        ttk.Label(panel, textvariable=self.material_hint, foreground="#4b5563", wraplength=650).grid(
            row=row, column=0, columnspan=3, sticky="w", pady=(5, 5))
        row += 1
        options = ttk.Frame(panel)
        options.grid(row=row, column=0, columnspan=3, sticky="w", pady=3)
        row += 1
        for key, caption, default in [("ocr", "图片 / 扫描 PDF 自动 OCR", True)]:
            variable = tk.BooleanVar(value=default)
            values[key] = variable
            ttk.Checkbutton(options, text=caption, variable=variable).pack(side="left", padx=(0, 12))
        self.material_settings_open = tk.BooleanVar(value=False)
        ttk.Checkbutton(panel, text="展开资料和渲染设置", variable=self.material_settings_open,
                        command=self.toggle_material_settings).grid(row=row, column=0, columnspan=3, sticky="w", pady=3)
        row += 1
        settings = self.material_settings = ttk.Frame(panel)
        settings.columnconfigure(1, weight=1)
        settings.grid(row=row, column=0, columnspan=3, sticky="ew")
        advanced_fields = [
            ("audience", "目标受众", "", None, None),
            ("requirements", "额外生成要求", "", None, None),
            ("build", "生成工作目录", "", None, "dir"),
            ("outline", "已编辑的大纲 JSON", "", None, "json"),
            ("render", "视频渲染方式", "powerpoint" if os.name == "nt" else "soffice", ["powerpoint", "soffice"], None),
            ("video_encoder", "视频编码", "自动（优先 GPU）", list(VIDEO_ENCODERS), None),
            ("cpu_threads", "视频 CPU 线程", "4", None, None),
        ]
        for index, (key, caption, default, choices, browse) in enumerate(advanced_fields):
            field(key, caption, default, choices, browse, target=settings, target_row=index, secret=key == "api_key")
        settings.grid_remove()
        values["stage"].trace_add("write", lambda *_: self.update_material_mode())
        values["slides_mode"].trace_add("write", lambda *_: self.update_material_page_mode())
        values["notes_mode"].trace_add("write", lambda *_: self.update_material_notes_mode())
        self.update_material_mode()
        self.update_material_page_mode()
        self.update_material_notes_mode()
        self.refresh_material_model_info()

    def open_pron_rules(self):
        from pronunciation import DEFAULT_RULES_PATH
        self.open_path(str(DEFAULT_RULES_PATH))

    def open_model_settings(self):
        tk, ttk = self.tk, self.ttk
        if self.model_dialog is not None and self.model_dialog.winfo_exists():
            self.model_dialog.deiconify()
            self.model_dialog.lift()
            return
        dialog = self.model_dialog = tk.Toplevel(self.window)
        dialog.title("本项目大模型配置")
        dialog.geometry("770x700")
        dialog.minsize(680, 620)
        dialog.transient(self.window)
        dialog.protocol("WM_DELETE_WINDOW", dialog.withdraw)
        body = ttk.Frame(dialog, padding=16)
        body.pack(fill="both", expand=True)
        body.columnconfigure(1, weight=1)
        ttk.Label(body, text="两个生成页面共用本配置。保存后下次自动读取；API Key 以当前 Windows 用户加密保存。",
                  wraplength=700).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 10))
        values = self.model_fields
        model_fields = [
            ("model_config", "配置文件", None),
            ("provider", "模型接口", ["openai", "anthropic", "google", "ollama", "azure_openai", "any2video"]),
            ("model", "模型名称 / Azure 部署名", None),
            ("base_url", "接口地址", None),
            ("api_key", "API Key（修改时填写）", None),
            ("api_key_env", "或 Key 环境变量名", None),
            ("responses", "OpenAI 接口模式", ["Chat Completions", "Responses"]),
            ("json_mode", "严格 JSON 输出", ["开启", "关闭"]),
            ("max_tokens", "输出 Token 上限", None),
            ("temperature", "温度（0–2）", None),
            ("model_timeout", "请求超时（秒）", None),
            ("reasoning", "推理开关", ["开启", "关闭"]),
            ("reasoning_effort", "推理强度", ["minimal", "low", "medium", "high"]),
        ]
        for row, (key, caption, choices) in enumerate(model_fields, 2):
            label = ttk.Label(body, text=caption, width=23)
            label.grid(row=row, column=0, sticky="w", pady=5)
            widget = (ttk.Combobox(body, textvariable=values[key], values=choices, state="readonly")
                      if choices else ttk.Entry(body, textvariable=values[key], show="●" if key == "api_key" else ""))
            widget.grid(row=row, column=1, sticky="ew", padx=(0, 8), pady=5)
            self.material_rows[key] = [label, widget]
            if key == "model_config":
                button = ttk.Button(body, text="选择…", command=lambda: self.browse(values["model_config"], "json"))
                button.grid(row=row, column=2)
                self.material_rows[key].append(button)
        ttk.Label(body, text="留空密码保留已保存的 Key；也可指定密钥环境变量。推理参数需模型支持。",
                  foreground="#4b5563", wraplength=680).grid(row=15, column=0, columnspan=3, sticky="w", pady=(8, 2))
        ttk.Label(body, textvariable=self.material_model_info, foreground="#4b5563", wraplength=680).grid(
            row=16, column=0, columnspan=3, sticky="w", pady=6)
        ttk.Label(body, textvariable=self.model_action_status, foreground="#215d98", wraplength=680).grid(
            row=17, column=0, columnspan=3, sticky="w", pady=4)
        buttons = ttk.Frame(body)
        buttons.grid(row=18, column=0, columnspan=3, sticky="e", pady=(10, 0))
        self.model_buttons = []
        for caption, operation in (("重新读取", "load"), ("测试连接", "test"), ("保存设置", "save")):
            button = ttk.Button(buttons, text=caption, command=lambda action=operation: self.model_operation(action))
            button.pack(side="left", padx=6)
            self.model_buttons.append(button)
        ttk.Button(buttons, text="关闭", command=dialog.withdraw).pack(side="left", padx=6)

    def model_operation(self, operation):
        if self.model_busy:
            return
        values = {key: variable.get() for key, variable in self.model_fields.items()}
        try:
            overrides = material_model_overrides(values)
        except ValueError as error:
            self.model_action_status.set(str(error))
            return
        self.model_busy = True
        self.model_action_status.set({"test": "正在真实请求模型，请稍候…", "save": "正在安全保存配置…", "load": "正在读取本项目配置…"}[operation])
        for button in self.model_buttons:
            button.configure(state="disabled")
        def perform():
            try:
                from authoring.settings import load_public_settings, load_model_config, save_model_settings, test_connection
                path = values["model_config"] or None
                if operation == "save":
                    public = {key: value for key, value in overrides.items() if key != "api_key"}
                    public.update(model=values["model"].strip(), api_key_env=values["api_key_env"].strip())
                    outcome = save_model_settings(public, api_key=values["api_key"].strip() or None, config_path=path)
                elif operation == "load":
                    outcome = load_public_settings(path)
                else:
                    outcome = test_connection(load_model_config(overrides, config_path=path))
                self.events.put((None, "model_operation", {"operation": operation, "result": outcome}))
            except Exception as error:
                detail = str(error)
                if values["api_key"]:
                    detail = detail.replace(values["api_key"], "[已隐藏 Key]")
                self.events.put((None, "model_operation", {"operation": operation, "error": detail}))
        threading.Thread(target=perform, daemon=True).start()

    def finish_model_operation(self, outcome):
        self.model_busy = False
        for button in self.model_buttons:
            if button.winfo_exists():
                button.configure(state="normal")
        if outcome.get("error"):
            self.model_action_status.set(outcome["error"])
            return
        result = outcome["result"]
        if outcome["operation"] == "test":
            self.model_action_status.set(("连接成功：" if result.get("ok") else "连接失败：") + str(result.get("message", "")))
        else:
            self.apply_public_model_settings(result)
            self.model_action_status.set("配置已安全保存，两页共用。" if outcome["operation"] == "save" else "已读取保存配置。")

    def refresh_material_sources(self):
        self.material_list.delete(0, "end")
        for source in material_sources(self.fields["materials"]["input"].get()):
            self.material_list.insert("end", source)

    def add_material_sources(self):
        from tkinter import filedialog
        paths = filedialog.askopenfilenames(parent=self.window, title="选择一份或多份资料", filetypes=[
            ("支持的资料", ' '.join('*' + suffix for suffix in SUPPORTED_EXTENSIONS)),
            ("图片", ' '.join('*' + suffix for suffix in IMAGE_EXTENSIONS)), ("所有文件", "*.*")])
        if paths:
            current = material_sources(self.fields["materials"]["input"].get())
            self.fields["materials"]["input"].set("\n".join(dict.fromkeys([*current, *paths])))

    def remove_material_sources(self):
        selected = set(self.material_list.curselection())
        current = material_sources(self.fields["materials"]["input"].get())
        self.fields["materials"]["input"].set("\n".join(path for index, path in enumerate(current) if index not in selected))

    def toggle_material_settings(self):
        self.material_settings.grid() if self.material_settings_open.get() else self.material_settings.grid_remove()
        self.window.update_idletasks()
        self.material_canvas.configure(scrollregion=self.material_canvas.bbox("all"))

    def update_material_mode(self):
        stage = material_stage(self.fields["materials"]["stage"].get())
        for key in ("avatar_ref", "avatar_pos", "avatar_size", "avatar_shape"):
            for widget in self.material_rows[key]:
                widget.grid() if stage == "avatar" else widget.grid_remove()
        self.material_hint.set({
            "outline": "先从资料生成 outline.json；可以编辑后在展开设置中选入，再生成 PPT。",
            "ppt": "按资料生成大纲、模板页面和详细 Notes，输出可编辑 PPTX。",
            "video": "按资料生成大纲、模板 PPT 和 Notes，再自动配音并输出视频。",
            "avatar": "完成 PPT、配音视频后，按每页配音生成同步口型并叠加数字人。宽度比例 0.22 表示画面宽度的 22%。",
        }[stage])

    def update_material_page_mode(self):
        automatic = material_page_mode(self.fields["materials"]["slides_mode"].get()) == "auto"
        self.material_rows["slides"][1].configure(state="disabled" if automatic else "normal")

    def update_material_notes_mode(self):
        automatic = material_notes_mode(self.fields["materials"]["notes_mode"].get()) == "auto"
        self.material_rows["notes_words"][1].configure(state="disabled" if automatic else "normal")

    def refresh_material_model_info(self):
        provider = self.model_fields["provider"].get()
        model = self.model_fields["model"].get()
        if not model:
            self.material_model_info.set("尚未配置模型；点击“大模型配置…”填写、测试并保存。")
            return
        has_key = bool(self.model_fields["api_key"].get()) or self.model_public_settings.get("has_api_key")
        self.material_model_info.set(f"本项目模型：{provider}/{model}；Key {'已配置' if has_key else '未设置（本地服务可不需要）'}")

    def update_voice_backend(self, mode):
        values = self.fields[mode]
        backend = values["tts"].get()
        previous = self.voice_backends.get(mode, backend)
        selected = voice_id(previous, values["voice"].get(), self.edge_voice_catalog)
        options = voice_options(backend, self.edge_voice_catalog)
        if previous != backend:
            selected = selected if selected in {item["id"] for item in options} else default_voice(backend)
        self.voice_backends[mode] = backend
        self.voice_widgets[mode].configure(values=[item["label"] for item in options], state="normal")
        values["voice"].set(voice_label(backend, selected, self.edge_voice_catalog))
        self.voice_buttons[mode].configure(state="normal" if backend == "edge" and not self.voice_refreshing else "disabled")
        self.voice_status[mode].set({"edge": "常用中文男女、方言和英语；可刷新在线列表。",
                                     "azure": "Azure 预置音色；可填写账号区域支持的自定义 ID。",
                                     "openai": "OpenAI 常用音色；兼容服务可填写自定义 speaker ID。",
                                     "cmd": "填写命令行配音工具需要的音色；留空不传默认 Edge 音色。"}[backend])

    def refresh_voices(self, mode):
        if self.voice_refreshing or self.fields[mode]["tts"].get() != "edge":
            return
        self.voice_refreshing = True
        self.voice_status[mode].set("正在读取在线音色列表…")
        for button in self.voice_buttons.values():
            button.configure(state="disabled")
        def fetch():
            try:
                self.events.put((None, "voices", {"catalog": fetch_edge_voices(), "mode": mode}))
            except Exception as error:
                self.events.put((None, "voices", {"error": str(error), "mode": mode}))
        threading.Thread(target=fetch, daemon=True).start()

    def finish_voice_refresh(self, outcome):
        self.voice_refreshing = False
        if outcome.get("catalog"):
            self.edge_voice_catalog = outcome["catalog"]
        for mode in self.voice_widgets:
            self.update_voice_backend(mode)
        mode = outcome["mode"]
        if outcome.get("error"):
            self.voice_status[mode].set("刷新失败，保留现有音色。")
            self.append("音色列表刷新失败，已保留预置/现有清单：" + outcome["error"] + "\n")
        else:
            self.voice_status[mode].set(f"已读取 {len(self.edge_voice_catalog)} 个在线音色，可选择或填写自定义 ID。")

    def update_convert_mode(self):
        values = self.fields["convert"]
        review = values["dry_run"].get()
        with_avatar = convert_stage(values["stage"].get()) == "avatar" and not review
        for widgets in self.convert_avatar_rows.values():
            for widget in widgets:
                widget.grid() if with_avatar else widget.grid_remove()
        self.convert_hint.set("仅校对备注；完成后可编辑讲稿，再继续出片。" if review else
            "先生成配音视频，再按每页音频生成同步口型；数字人成片另存为“视频名_avatar.mp4”。宽度比例 0.22 表示画面宽度的 22%。" if with_avatar else
            "按所选讲稿处理方式生成配音视频；生成或完善的 Notes 会保存在独立 PPT 副本中。")

    def update_avatar_mode(self):
        driver = avatar_driver(self.fields["avatar"]["driver"].get())
        active = {"driver_cmd": driver == "cmd", "driver_cwd": driver == "cmd",
                  "avatar_video": driver == "video", "ref": driver != "video", "idle": driver != "video"}
        for key, visible in active.items():
            for widget in self.avatar_rows[key]:
                widget.grid() if visible else widget.grid_remove()
        self.avatar_hint.set({
            "musetalk": "使用 PPT 每页配音生成同步口型；同一任务只在首次加载模型，后续页面复用并并行合成。请选择原 PPT 的中间文件目录。",
            "static": "照片静止或参考视频循环播放，不会根据 PPT 配音调整嘴型。",
            "cmd": "使用自定义口型驱动，逐页传入配音。命令支持 {audio}、{ref}、{out}，也可填写 @命令文件。",
            "video": "叠加已制作好的数字人视频，保留 PPT 成片的原音轨。",
        }[driver])

    def browse(self, variable, kind):
        from tkinter import filedialog
        if kind == "dir":
            path = filedialog.askdirectory(parent=self.window)
        elif kind == "save":
            path = filedialog.asksaveasfilename(parent=self.window, defaultextension=".mp4", filetypes=[("MP4", "*.mp4")])
        elif kind == "save_pptx":
            path = filedialog.asksaveasfilename(parent=self.window, defaultextension=".pptx", filetypes=[("PowerPoint", "*.pptx")])
        else:
            extensions = {"pptx": "*.pptx", "template": "*.pptx *.potx", "video": "*.mp4 *.mov *.mkv *.webm", "audio": "*.mp3 *.wav *.m4a", "json": "*.json"}
            path = filedialog.askopenfilename(parent=self.window, filetypes=[("支持的文件", extensions.get(kind, "*.*")), ("所有文件", "*.*")])
        if path:
            variable.set(path)

    def append(self, text):
        self.log.configure(state="normal")
        self.log.insert("end", text)
        self.log.see("end")
        self.log.configure(state="disabled")

    def start(self):
        from tkinter import messagebox
        if self.closed or (self.thread and self.thread.is_alive()):
            return
        try:
            mode = self.mode()
            values = {k: v.get() for k, v in self.fields[mode].items()}
            command = make_command(mode, values, self.advanced.get())
            inputs = material_sources(values["input"]) if mode == "materials" else [command[3]]
            if any(not Path(path).is_file() for path in inputs):
                raise ValueError("输入文件不存在")
            environment = material_environment(values) if mode in ("materials", "convert") else None
            redactions = (str(values.get("api_key", "")).strip(),) if mode in ("materials", "convert") else ()
        except ValueError as exc:
            messagebox.showerror("无法开始", str(exc), parent=self.window)
            return
        if self.result_temp is not None:
            self.result_temp.cleanup()
            self.result_temp = None
        self.task_context = {"mode": mode, "command": command, "started_at": time.time()}
        if mode == "materials":
            self.result_temp = tempfile.TemporaryDirectory(prefix="ppt_gui_result_")
            result_path = str(Path(self.result_temp.name) / "result.json")
            command += ["--result", result_path]
            self.task_context["result_file"] = result_path
        self.last_result = self.task_result = None
        self.task_result_error = ""
        self.result_button.configure(state="disabled")
        self.start_button.configure(state="disabled")
        self.import_button.configure(state="disabled")
        self.stop_button.configure(state="normal")
        self.status.set("运行中")
        self.append("\n开始任务…\n")
        self.cancel_event.clear()
        with self.process_lock:
            self.process = None
            self.terminating = False
        self.task_id += 1
        self.thread = threading.Thread(target=self.worker, args=(command, environment, redactions, self.task_context), daemon=True)
        self.thread.start()

    def worker(self, command, environment=None, redactions=(), context=None):
        task_id = self.task_id
        process = None
        try:
            if self.cancel_event.is_set():
                self.events.put((task_id, "done", 130))
                return
            flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
            process = subprocess.Popen(command, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                            text=True, encoding="utf-8", errors="replace", creationflags=flags,
                                            start_new_session=os.name != "nt", env=environment)
            with self.process_lock:
                self.process = process
            # stop()/close() can run while Popen is still creating the child.
            if self.cancel_event.is_set():
                self.request_stop(process)
            for line in process.stdout:
                for secret in redactions:
                    if secret:
                        line = line.replace(secret, "[已隐藏 API Key]")
                self.events.put((task_id, "line", line))
            code = process.wait()
            if code == 0 and not self.cancel_event.is_set() and context is not None:
                try:
                    result = load_task_result(context)
                    self.events.put((task_id, "result", result))
                except (ValueError, OSError, KeyError, TypeError, SystemExit) as error:
                    self.events.put((task_id, "result_error", str(error)))
            self.events.put((task_id, "done", code))
        except Exception as exc:
            detail = str(exc)
            for secret in redactions:
                if secret:
                    detail = detail.replace(secret, "[已隐藏 API Key]")
            self.events.put((task_id, "line", detail + "\n"))
            self.events.put((task_id, "done", 1))
        finally:
            if process and process.stdout:
                close = getattr(process.stdout, "close", None)
                if close:
                    close()

    def poll(self):
        if self.closed:
            return
        try:
            while True:
                task_id, kind, value = self.events.get_nowait()
                if task_id is None and kind == "model_operation":
                    self.finish_model_operation(value)
                    continue
                if task_id is None and kind == "voices":
                    self.finish_voice_refresh(value)
                    continue
                if task_id != self.task_id:
                    continue
                if kind == "line":
                    self.append(value)
                elif kind == "result":
                    self.task_result = value
                elif kind == "result_error":
                    self.task_result_error = value
                elif kind == "done":
                    self.start_button.configure(state="normal")
                    self.import_button.configure(state="normal")
                    self.stop_button.configure(state="disabled")
                    self.finish_task(value)
        except queue.Empty:
            pass
        self.window.after(100, self.poll)

    def finish_task(self, code):
        """Called only by Tk poll(), after the worker has joined the child process."""
        if self.cancel_event.is_set() or code == 130:
            self.status.set("已取消")
            self.append("\n任务已取消。已生成的中间文件保留，可重新开始后复用缓存。\n")
            return
        result = getattr(self, "task_result", None)
        problem = getattr(self, "task_result_error", "")
        if code != 0 or not result or problem:
            self.status.set(f"任务失败（退出码 {code}）" if code else "产物未确认")
            message = problem or f"任务未完成（退出码 {code}）。请检查上方日志；已完成的中间产物会保留。"
            self.append("\n" + message + "\n")
            self.show_result_window(None, title="任务失败" if code else "任务结束，产物未确认", message=message)
            return
        self.last_result = result
        artifacts = result_artifacts(result)
        summary = "任务完成！"
        if result.get("slide_count"):
            summary += f"共 {result['slide_count']} 页。"
        summary += "已生成：" + "、".join(item["label"] for item in artifacts) + "。"
        self.status.set("任务完成")
        self.append("\n" + summary + "\n")
        for item in artifacts:
            self.append(f"{item['label']}：{item['path']}\n")
        self.append("点击“查看结果”可打开文件，或使用“打开输出目录”。\n")
        self.result_button.configure(state="normal")
        self.show_result_window(result, message=summary)

    def show_result_window(self, result, *, title=None, message=None):
        if self.closed:
            return
        if self.completion_window is not None and self.completion_window.winfo_exists():
            self.completion_window.destroy()
        dialog = self.completion_window = self.tk.Toplevel(self.window)
        dialog.title(title or "任务完成")
        dialog.transient(self.window)
        dialog.minsize(650, 180)
        panel = self.ttk.Frame(dialog, padding=18)
        panel.pack(fill="both", expand=True)
        panel.columnconfigure(0, weight=1)
        self.ttk.Label(panel, text=title or "生成完成", font=("Microsoft YaHei UI", 15, "bold")).grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 8))
        self.ttk.Label(panel, text=message or "以下是本次实际生成的文件，可直接打开：", wraplength=730).grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(0, 10))
        row = 2
        for artifact in result_artifacts(result or {}):
            self.ttk.Label(panel, text=artifact["label"] + "：" + artifact["path"], wraplength=630).grid(
                row=row, column=0, sticky="w", pady=5, padx=(0, 12))
            self.ttk.Button(panel, text="打开", command=lambda path=artifact["path"]: self.open_path(path)).grid(
                row=row, column=1, sticky="e", pady=5)
            row += 1
        buttons = self.ttk.Frame(panel)
        buttons.grid(row=row, column=0, columnspan=2, sticky="e", pady=(12, 0))
        if result:
            if result.get("pptx") and Path(result["pptx"]).is_file():
                self.ttk.Button(buttons, text="编辑逐页备注…", command=lambda: self.open_notes_editor(result["pptx"])).pack(side="left", padx=6)
            self.ttk.Button(buttons, text="打开输出目录", command=self.open_output).pack(side="left", padx=6)
        self.ttk.Button(buttons, text="关闭", command=dialog.destroy).pack(side="left", padx=6)
        # A normal Toplevel is intentionally non-modal: no grab_set/wait_window.
        dialog.lift()

    def edit_input_notes(self):
        self.open_notes_editor(self.fields["convert"]["input"].get())

    def open_notes_editor(self, path):
        from tkinter import messagebox
        origin_mode = self.mode()
        try:
            from notes_editor import NotesEditor
            if not path or not Path(path).is_file():
                raise ValueError("请先选择或生成需要编辑备注的 PPTX")
            return NotesEditor(self.window, path, on_continue=lambda saved:
                               self.continue_with_ppt(saved, start=True, origin_mode=origin_mode))
        except (ValueError, OSError, RuntimeError) as error:
            messagebox.showerror("无法编辑备注", str(error), parent=self.window)

    def continue_with_ppt(self, path, *, start=False, origin_mode=None):
        values = self.fields["convert"]
        if (origin_mode or self.mode()) == "materials":
            for key in ("tts", "voice", "speech_speed", "render", "video_encoder", "cpu_threads"):
                values[key].set(self.fields["materials"][key].get())
            values["stage"].set("生成 PPT 和配音视频")
        values["input"].set(str(Path(path).resolve()))
        values["notes_mode"].set("保留原 Notes")
        values["output"].set("")
        values["build"].set("")
        self.advanced.set("")
        values["dry_run"].set(False)
        self.tabs.select(0)
        self.append("已载入编辑后的 PPT；本次保留原 Notes，不再由模型覆盖人工讲稿。\n")
        if start:
            self.start()

    def stop(self):
        self.cancel_event.set()
        with self.process_lock:
            process = self.process
        if process and process.poll() is None:
            self.request_stop(process)
        self.status.set("已请求停止")

    def request_stop(self, process):
        with self.process_lock:
            if self.terminating:
                return
            self.terminating = True
        # Never wait for taskkill / a child process on Tk's event thread.
        def terminate():
            try:
                if process.poll() is not None:
                    return
                if os.name == "nt":
                    subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True,
                                   creationflags=subprocess.CREATE_NO_WINDOW, timeout=10)
                else:
                    import signal
                    os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    if os.name == "nt":
                        process.kill()
                    else:
                        import signal
                        os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            except Exception as exc:
                self.events.put((self.task_id, "line", f"停止任务失败: {exc}\n"))
        # Non-daemon ensures closing the window cannot abandon the process tree.
        threading.Thread(target=terminate, daemon=False).start()

    def close(self):
        self.closed = True
        self.stop()
        # A worker inside Popen must publish/cancel its child before interpreter exit.
        if self.thread and self.thread.is_alive():
            self.window.withdraw()
            self.window.after(50, self.finish_close)
            return
        self.window.destroy()

    def finish_close(self):
        if self.thread and self.thread.is_alive():
            self.window.after(50, self.finish_close)
        else:
            self.window.destroy()

    def show_help(self):
        script = ROOT / {"convert": "ppt2video.py", "avatar": "avatar_pip.py", "materials": "materials2video.py"}[self.mode()]
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        result = subprocess.run([console_python(), str(script), "--help"], capture_output=True, text=True,
                                encoding="utf-8", errors="replace", creationflags=flags)
        self.append(result.stdout + result.stderr)

    def open_output(self):
        if self.last_result:
            artifacts = result_artifacts(self.last_result)
            if artifacts:
                preferred = next((item for key in ("avatar", "video", "pptx", "outline")
                                  for item in artifacts if item["key"] == key), artifacts[0])
                self.open_path(str(Path(preferred["path"]).parent))
                return
        values = self.fields[self.mode()]
        source = values["output"].get() or values["input"].get()
        if self.mode() == "materials":
            source = values["output"].get()
            if not source:
                directory = ROOT / "outputs"
                directory.mkdir(exist_ok=True)
                self.open_path(str(directory))
                return
        if not source:
            return
        directory = str(Path(source).resolve().parent)
        self.open_path(directory)

    def open_path(self, path):
        from tkinter import messagebox
        try:
            if not Path(path).exists():
                raise OSError("文件或目录已经不存在")
            if os.name == "nt":
                os.startfile(str(path))
            else:
                subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(path)])
        except OSError as error:
            messagebox.showerror("无法打开", str(error), parent=self.window)

    def import_master(self):
        from tkinter import filedialog, messagebox
        from ppt_master_bridge import prepare_deck
        if self.thread and self.thread.is_alive():
            return
        project = filedialog.askdirectory(parent=self.window, title="选择项目成品目录（包含 exports）")
        if not project:
            return
        try:
            exports = list((Path(project) / "exports").glob("*.pptx"))
            choice = None
            if len(exports) > 1:
                choice = filedialog.askopenfilename(parent=self.window, initialdir=str(Path(project) / "exports"),
                                                     filetypes=[("PPTX", "*.pptx")], title="选择要转换的导出")
                if not choice:
                    return
            destination = ROOT / "imports" / Path(project).name
            deck = prepare_deck(project, destination, deck=choice)
            self.fields["convert"]["input"].set(str(deck))
            self.tabs.select(0)
            self.append(f"已导入项目成品: {deck}\n")
        except (ValueError, OSError) as exc:
            messagebox.showerror("导入失败", str(exc), parent=self.window)


def startup_file(source):
    """Validate a file dropped onto the launcher and select the correct workflow."""
    path = Path(source).expanduser().resolve()
    if not path.is_file():
        raise ValueError(f"输入文件不存在: {path}")
    if path.suffix.lower() == ".pptx":
        return "convert", path
    if path.suffix.lower() in (".mp4", ".mov", ".mkv", ".webm"):
        return "avatar", path
    if path.suffix.lower() in MATERIAL_SUFFIXES:
        return "materials", path
    raise ValueError("启动时请选择文字、文档、PPTX、JPG/PNG/BMP 等图片资料或视频文件")


def main(argv=None):
    import argparse
    import tkinter as tk
    from tkinter import messagebox
    parser = argparse.ArgumentParser(description="PPT 转视频桌面界面；可将文件拖到 launch_gui.cmd")
    parser.add_argument("input", nargs="?", help="可选资料、PPTX 或视频文件")
    args = parser.parse_args(argv)
    window = tk.Tk()
    app = DesktopApp(window)
    if args.input:
        try:
            mode, path = startup_file(args.input)
            app.fields[mode]["input"].set(str(path))
            app.tabs.select({"convert": 0, "avatar": 1, "materials": 2}[mode])
        except ValueError as exc:
            messagebox.showerror("无法打开文件", str(exc), parent=window)
    window.mainloop()


if __name__ == "__main__":
    main()
