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

from avatar_pip import parse_position, split_cmd
from process_runtime import console_python
from tts_voices import (LOCAL_LABEL, LOCAL_VOICE, TTS_BACKENDS, default_voice, fetch_edge_voices,
                        voice_id, voice_label, voice_labels, voice_options)
from authoring.sources import SUPPORTED_EXTENSIONS, IMAGE_EXTENSIONS

ROOT = Path(__file__).resolve().parent
AVATAR_DRIVERS = {
    "对口型（MuseTalk）": "musetalk",
    "静态 / 待机": "static",
    "自定义口型命令": "cmd",
    "已有数字人视频": "video",
}
ENGLISH_PPT_STAGE = "生成可编辑的PPT和详细备注（全英文）"
MATERIAL_STAGES = {"仅生成大纲（可编辑）": "outline", "生成 PPT 和详细备注（可编辑）": "ppt",
                   ENGLISH_PPT_STAGE: "ppt",
                   "生成 PPT 和配音视频": "video", "生成视频并添加对口型数字人": "avatar"}
CONVERT_VIDEO = "生成 PPT 和配音视频"
CONVERT_AVATAR = "生成 PPT 和配音视频并添加对口型数字人"
CONVERT_STAGES = {CONVERT_VIDEO: "video", CONVERT_AVATAR: "avatar"}
PPT_NOTES_MODES = {"模型生成/完善讲稿": "enhance", "仅补缺失讲稿": "missing", "保留原 Notes": "keep"}
MATERIAL_PAGE_MODES = {"指定页数": "fixed", "按内容自动决定": "auto"}
MATERIAL_NOTES_MODES = {"指定字数": "fixed", "按页内容自适应": "auto"}
MATERIAL_OUTLINE_DETAILS = {"详细教学": "detailed", "简洁概览": "compact"}
MATERIAL_AVATAR_POSITIONS = {
    "左上角": "tl", "顶部居中": "tc", "右上角": "tr",
    "左侧居中": "ml", "正中央": "mc", "右侧居中": "mr",
    "左下角": "bl", "底部居中": "bc", "右下角": "br",
}
MATERIAL_AVATAR_SHAPES = {"圆形": "circle", "圆角矩形": "rounded", "矩形": "rect"}
MATERIAL_VISUALS = {"自动生成": "auto", "关闭": "off"}
VIDEO_ENCODERS = {"自动（优先 GPU）": "auto", "NVIDIA GPU": "nvenc", "CPU": "cpu"}
SPEECH_SPEEDS = {"标准语速（1.0 倍）": "1.0", "快速播放（1.1 倍）": "1.1"}
MATERIAL_SUFFIXES = set(SUPPORTED_EXTENSIONS)
DEFAULT_TEMPLATE = "F:/BaiduSyncdisk/自媒体素材/PPT模板/PPT-Template-XHS-CN-v5.pptx"
GUI_PREFERENCES_PATH = ROOT / ".settings" / "gui.json"
# The log keeps at least this height (header and about six lines) when a long form shrinks.
LOG_MIN_HEIGHT = 150
# Remembered between sessions: reusable choices only. Inputs, outputs, work
# directories, per-project media, review-only runs and secrets start fresh.
PERSISTED_FIELDS = {
    "convert": ("stage", "notes_mode", "notes_words", "render", "tts", "speech_speed", "voice", "workers",
                "video_encoder", "cpu_threads", "subtitles", "vertical",
                "avatar_ref", "avatar_pos", "avatar_size", "avatar_shape"),
    "avatar": ("driver", "ref", "driver_cmd", "driver_cwd", "shape", "pos", "size", "video_encoder", "cpu_threads"),
    "materials": ("stage", "ocr", "tts", "speech_speed", "voice", "avatar_ref", "avatar_pos", "avatar_size",
                  "avatar_shape", "slides_mode", "slides", "notes_mode", "notes_words", "outline_detail", "visuals",
                  "template", "english_template", "render", "video_encoder", "cpu_threads"),
}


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


def avatar_position(value):
    return parse_position(MATERIAL_AVATAR_POSITIONS.get(value, value))


def position_label(value):
    pos = avatar_position(value)
    for label, code in MATERIAL_AVATAR_POSITIONS.items():
        if pos == code:
            return label
    x, y = pos.split(",")
    return f"{x}%, {y}%"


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
    sox = ROOT / ".tools" / "sox"
    if values.get("tts") == "local" and (sox / "sox.exe").is_file():
        child_env["PATH"] = str(sox) + os.pathsep + child_env.get("PATH", "")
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
    video_label = "配音视频（无数字人）" if merged.get("avatar") else "配音视频"
    for key, label in (("avatar", "数字人成片（对口型）" if merged.get("stage") == "avatar" and merged.get("video") else "数字人视频"),
                       ("pptx", "PPT"), ("video", video_label),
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
    english_only = values.get("stage") == ENGLISH_PPT_STAGE
    command += ["--stage", stage]
    if english_only:
        command += ["--english-only", "--language", "en-US"]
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
        value = ((str(values.get('english_template') or '').strip() or 'clean')
                 if english_only and key == 'template' else str(values.get(key, "")).strip())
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
        append_avatar_placement(command, values)
        if str(values.get("avatar_size", "")).strip():
            command += ["--avatar-size", str(values["avatar_size"]).strip()]
    append_encoding_arguments(command, values)
    append_speech_speed_argument(command, values)
    extra = split_cmd(advanced)
    if any(token == "--api-key" or token.startswith("--api-key=") for token in extra):
        raise ValueError("API Key 请填在密码框或使用 --api-key-env，不能放入高级参数")
    if english_only and any(token.startswith('--') and any(
            flag.startswith(token.split('=', 1)[0]) for flag in ('--language', '--stage', '--template')) for token in extra):
        raise ValueError("全英文选项使用独立的语言、阶段与英文模板设置，请移除高级参数中的 --stage、--language 和 --template")
    command.extend(extra)
    append_model_arguments(command, values)
    return command


def append_avatar_placement(command, values):
    if values.get("avatar_pos"):
        command += ["--avatar-pos", avatar_position(values["avatar_pos"].strip())]
    shape = str(values.get("avatar_shape", "")).strip()
    if shape:
        shape = MATERIAL_AVATAR_SHAPES.get(shape, shape)
        if shape not in MATERIAL_AVATAR_SHAPES.values():
            raise ValueError("请选择有效的数字人形状")
        command += ["--avatar-shape", shape]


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
            append_avatar_placement(command, values)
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
        if values.get("pos"):
            command += ["--pos", avatar_position(values["pos"])]
        mapping.update(shape="shape", size="size")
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
        from tkinter import font as tkfont, ttk
        self.tk, self.ttk, self.tkfont, self.window = tk, ttk, tkfont, window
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
        self.scroll_canvases, self.form_panels, self.form_toolbars = set(), {}, {}
        self._fit_pending, self._fit_job, self._tab_strip = False, None, 0
        self.more_open, self.more_sections, self.field_choices = {}, {}, {}
        self.preferences_path = None
        self._fit_window()
        style = ttk.Style(window)
        self._background = style.lookup("TFrame", "background") or "SystemButtonFace"
        base = tkfont.nametofont("TkDefaultFont")
        style.configure("Primary.TButton", font=(base.actual("family"), base.actual("size"), "bold"), padding=(16, 4))
        style.configure("Hint.TLabel", foreground="#4b5563")
        shell = self.shell = ttk.Frame(window, padding=(14, 10, 14, 10))
        shell.pack(fill="both", expand=True)
        shell.columnconfigure(0, weight=1)
        heading = self.shell_heading = ttk.Frame(shell)
        heading.grid(row=0, column=0, sticky="ew")
        ttk.Label(heading, text="PPT 转讲解视频", font=("Microsoft YaHei UI", 16, "bold")).pack(side="left")
        ttk.Label(heading, text="先校对备注，再生成视频。配音、字幕与数字人均可独立重跑。", style="Hint.TLabel").pack(
            side="left", padx=(14, 0), pady=(6, 0))
        # Top to bottom: settings at their natural height, then the actions
        # that use them, then the log, which takes all remaining height.
        self.tabs = ttk.Notebook(shell)
        self.tabs.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        self.build_convert_tab()
        self.build_avatar_tab()
        self.build_materials_tab()
        self._build_actions(shell)
        self.log_frame = self._build_log(shell)
        self.log_frame.grid(row=4, column=0, sticky="nsew", pady=(8, 0))
        shell.rowconfigure(4, weight=1)
        # The tab strip and notebook border: notebook request minus its tallest page's request.
        window.update_idletasks()
        self._tab_strip = max(0, self.tabs.winfo_reqheight() - max(
            self.tabs.nametowidget(page).winfo_reqheight() for page in self.tabs.tabs()))
        shell.bind("<Configure>", self._schedule_fit, add="+")
        self.tabs.bind("<<NotebookTabChanged>>", self._schedule_fit, add="+")
        self._install_wheel_routing()
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.window.bind("<Destroy>", self._on_destroy, add="+")
        self._poll_job = self.window.after(100, self.poll)
        self._schedule_fit()

    def _on_destroy(self, event):
        # Pending callbacks would call Tcl commands that no longer exist.
        if event.widget is self.window:
            for job in (self._poll_job, self._fit_job if self._fit_pending else None):
                if job:
                    self.window.after_cancel(job)
            self._poll_job, self._fit_pending = None, False

    def _current_canvas(self):
        return (self.convert_canvas, self.avatar_canvas, self.material_canvas)[
            ("convert", "avatar", "materials").index(self.mode())]

    def _schedule_fit(self, *_):
        if not self._fit_pending and not self.closed:
            self._fit_pending = True
            self._fit_job = self.window.after_idle(self._fit_form)

    def _fit_form(self):
        """Size the current page to its content; shrink it (and scroll) only to keep the log visible.

        Uses only sizes that do not depend on the form's own height (window
        height and the requested heights of the fixed rows), so it settles in
        one pass instead of chasing a layout that is still changing.
        """
        self._fit_pending = False
        if self.closed:
            return
        current = self._current_canvas()
        content = max(1, self.form_panels[current].winfo_reqheight())
        # Other pages must not stretch the notebook to their height.
        for canvas in self.scroll_canvases:
            if canvas is not current and int(canvas.cget("height")) != 1:
                canvas.configure(height=1)
        interior = self.shell.winfo_height() - 20
        if interior <= 1:
            height = content
        else:
            fixed = self.shell_heading.winfo_reqheight() + self.action_bar.winfo_reqheight() + 8 + 10 + 8
            if self.advanced_row.winfo_manager():
                fixed += self.advanced_row.winfo_reqheight() + 8
            page = self._tab_strip + self.form_toolbars[current].winfo_reqheight()
            height = max(120, min(content, interior - fixed - page - LOG_MIN_HEIGHT))
        if int(current.cget("height")) != height:
            current.configure(height=height)

    def _fit_window(self):
        """Open at a size that fits this screen instead of a fixed 920x840."""
        screen_width, screen_height = self.window.winfo_screenwidth(), self.window.winfo_screenheight()
        width, height = min(1120, screen_width - 60), min(880, screen_height - 90)
        self.window.geometry(f"{width}x{height}+{max(0, (screen_width - width) // 2)}+"
                             f"{max(0, (screen_height - height - 60) // 2)}")
        self.window.minsize(min(820, width), min(560, height))

    def _build_actions(self, shell):
        tk, ttk = self.tk, self.ttk
        bar = self.action_bar = ttk.Frame(shell)
        bar.grid(row=3, column=0, sticky="ew", pady=(10, 0))
        self.advanced = tk.StringVar()
        self.advanced_open = tk.BooleanVar(value=False)
        row = self.advanced_row = ttk.Frame(shell)
        row.grid(row=2, column=0, sticky="ew", pady=(8, 0))
        row.grid_remove()
        ttk.Label(row, text="高级参数").pack(side="left")
        ttk.Entry(row, textvariable=self.advanced).pack(side="left", fill="x", expand=True, padx=8)
        ttk.Label(row, text="当前页的命令行参数，含空格的路径加双引号", style="Hint.TLabel").pack(side="left")
        self.start_button = ttk.Button(bar, text="开始任务", style="Primary.TButton", command=self.start)
        self.start_button.pack(side="left")
        self.stop_button = ttk.Button(bar, text="停止", command=self.stop, state="disabled")
        self.stop_button.pack(side="left", padx=(8, 0))
        ttk.Separator(bar, orient="vertical").pack(side="left", fill="y", padx=12, pady=2)
        self.result_button = ttk.Button(bar, text="查看结果", command=lambda: self.show_result_window(self.last_result),
                                        state="disabled")
        self.result_button.pack(side="left")
        ttk.Button(bar, text="打开输出目录", command=self.open_output).pack(side="left", padx=(8, 0))
        self.import_button = ttk.Button(bar, text="导入项目成品", command=self.import_master)
        self.import_button.pack(side="left", padx=(8, 0))
        ttk.Separator(bar, orient="vertical").pack(side="left", fill="y", padx=12, pady=2)
        ttk.Button(bar, text="查看参数说明", command=self.show_help).pack(side="left")
        ttk.Checkbutton(bar, text="高级参数", variable=self.advanced_open, command=self.toggle_advanced).pack(
            side="left", padx=(12, 0))
        self.status = tk.StringVar(value="就绪")
        ttk.Label(bar, textvariable=self.status).pack(side="right")
        self.advanced.trace_add("write", lambda *_: self._advanced_changed())

    def _advanced_changed(self):
        # Hidden flags would still change the command, so non-empty ones stay visible.
        if self.advanced.get().strip() and not self.advanced_open.get():
            self.advanced_open.set(True)
            self.toggle_advanced()

    def toggle_advanced(self):
        if self.advanced_open.get() or self.advanced.get().strip():
            self.advanced_open.set(True)
            self.advanced_row.grid()
        else:
            self.advanced_row.grid_remove()
        self._schedule_fit()

    def _build_log(self, parent):
        ttk = self.ttk
        from tkinter.scrolledtext import ScrolledText
        frame = ttk.Frame(parent)
        header = ttk.Frame(frame)
        header.pack(side="top", fill="x", pady=(0, 2))
        ttk.Label(header, text="运行日志").pack(side="left")
        ttk.Button(header, text="清空日志", command=self.clear_log).pack(side="right")
        self.log = ScrolledText(frame, height=6, font=("Consolas", 10), state="disabled")
        self.log.pack(side="top", fill="both", expand=True)
        return frame

    def clear_log(self):
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")

    def _form_tab(self, title):
        """A notebook page: a fixed toolbar and a form that fills the height and scrolls only when needed."""
        tk, ttk = self.tk, self.ttk
        page = ttk.Frame(self.tabs)
        self.tabs.add(page, text=f" {title} ")
        toolbar = ttk.Frame(page, padding=(10, 8, 10, 2))
        toolbar.pack(side="top", fill="x")
        body = ttk.Frame(page)
        body.pack(side="top", fill="both", expand=True)
        canvas = tk.Canvas(body, highlightthickness=0, borderwidth=0, yscrollincrement=20, background=self._background)
        scrollbar = ttk.Scrollbar(body, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side="left", fill="both", expand=True)
        panel = ttk.Frame(canvas, padding=(10, 2, 10, 8))
        panel.columnconfigure(0, weight=1)
        item = canvas.create_window((0, 0), window=panel, anchor="nw")

        def sync(_event=None):
            height, visible = panel.winfo_reqheight(), canvas.winfo_height()
            canvas.configure(scrollregion=(0, 0, max(1, canvas.winfo_width()), height))
            self._schedule_fit()
            if visible <= 1:
                return
            # Hysteresis: a scrollbar that changes the width cannot flip itself back.
            if height > visible and not scrollbar.winfo_manager():
                scrollbar.pack(side="right", fill="y", before=canvas)
            elif height < visible - 24 and scrollbar.winfo_manager():
                scrollbar.pack_forget()
                canvas.yview_moveto(0)

        panel.bind("<Configure>", sync, add="+")
        canvas.bind("<Configure>", lambda event: (canvas.itemconfigure(item, width=event.width), sync()), add="+")
        self.scroll_canvases.add(canvas)
        self.form_panels[canvas] = panel
        self.form_toolbars[canvas] = toolbar
        return toolbar, canvas, panel

    def _section(self, panel, title, row):
        frame = self.ttk.Labelframe(panel, text=f" {title} ", padding=(10, 2, 10, 6))
        frame.grid(row=row, column=0, sticky="ew", pady=(6, 2))
        frame.columnconfigure(1, weight=1, uniform="field")
        frame.columnconfigure(3, weight=1, uniform="field")
        return frame

    def _field(self, mode, parent, key, caption, default="", *, row, column=0, choices=None, editable=False,
               browse=None, span=False, secret=False):
        """Label and control in a section grid; ``span`` rows use the full width plus a browse column."""
        tk, ttk = self.tk, self.ttk
        variable = tk.StringVar(value=default)
        self.fields[mode][key] = variable
        label = ttk.Label(parent, text=caption)
        label.grid(row=row, column=column, sticky="w", padx=(0, 10) if column == 0 else (18, 10), pady=3)
        if choices:
            widget = ttk.Combobox(parent, textvariable=variable, values=list(choices),
                                  state="normal" if editable else "readonly")
            self.field_choices[(mode, key)] = None if editable else list(choices)
        else:
            widget = ttk.Entry(parent, textvariable=variable, show="●" if secret else "")
        widget.grid(row=row, column=column + 1, columnspan=3 if span else 1, sticky="ew", pady=3)
        widgets = [label, widget]
        if browse:
            button = ttk.Button(parent, text="选择…", command=lambda: self.browse(variable, browse))
            button.grid(row=row, column=4, sticky="w", padx=(8, 0), pady=3)
            widgets.append(button)
        return widgets

    def _hint(self, parent, variable, row, column=0):
        label = self.ttk.Label(parent, textvariable=variable, style="Hint.TLabel", wraplength=600)
        label.grid(row=row, column=column, columnspan=5 - column, sticky="w", pady=(2, 2))
        parent.bind("<Configure>", lambda event: label.configure(wraplength=max(300, event.width - 40)), add="+")
        return label

    def _voice_row(self, mode, parent, row, caption):
        tk, ttk = self.tk, self.ttk
        widgets = self._field(mode, parent, "voice", caption, voice_label("edge", default_voice("edge")), row=row,
                              span=True, choices=voice_labels("edge"), editable=True)
        self.voice_widgets[mode] = widgets[1]
        button = self.voice_buttons[mode] = ttk.Button(parent, text="刷新音色", command=lambda: self.refresh_voices(mode))
        button.grid(row=row, column=4, sticky="w", padx=(8, 0), pady=3)
        self.voice_status[mode] = tk.StringVar(value="常用音色；可刷新在线列表或填写自定义 ID。")
        self._hint(parent, self.voice_status[mode], row + 1, column=1)
        self.voice_backends[mode] = "edge"
        self.fields[mode]["tts"].trace_add("write", lambda *_: self.update_voice_backend(mode))
        self.fields[mode]["voice"].trace_add("write", lambda *_: self.select_local_voice(mode))
        return widgets

    def select_local_voice(self, mode):
        fields = self.fields[mode]
        if fields["tts"].get() == "edge" and fields["voice"].get() in (LOCAL_LABEL, LOCAL_VOICE.name):
            fields["tts"].set("local")

    def _more_section(self, mode, panel, row, caption):
        """Rarely changed settings, collapsed by default and remembered between sessions."""
        variable = self.more_open[mode] = self.tk.BooleanVar(value=False)
        self.ttk.Checkbutton(panel, text=caption, variable=variable, command=lambda: self.toggle_more(mode)).grid(
            row=row, column=0, sticky="w", pady=(8, 0))
        frame = self.more_sections[mode] = self._section(panel, "更多设置", row + 1)
        frame.grid_remove()
        return frame

    def toggle_more(self, mode):
        frame = self.more_sections[mode]
        canvas = {"convert": self.convert_canvas, "avatar": self.avatar_canvas, "materials": self.material_canvas}[mode]
        if not self.more_open[mode].get():
            frame.grid_remove()
            return
        frame.grid()
        self.window.update_idletasks()
        # Let the page grow first; scroll only if the window cannot show it all.
        self._fit_form()
        self.window.update_idletasks()
        panel_height = max(1, frame.master.winfo_reqheight())
        canvas.configure(scrollregion=(0, 0, max(1, canvas.winfo_width()), panel_height))
        # Bring the expanded settings into view instead of leaving them below the fold.
        bottom = frame.winfo_y() + frame.winfo_reqheight() + 8
        if canvas.winfo_height() > 1 and bottom > canvas.canvasy(canvas.winfo_height()):
            canvas.yview_moveto(max(0.0, (bottom - canvas.winfo_height()) / panel_height))

    def _align_labels(self, sections):
        """Line up label and control columns across the sections of one page."""
        font = self.tkfont.nametofont("TkDefaultFont")
        for column, padding in ((0, 12), (2, 30)):
            widths = [font.measure(widget.cget("text")) for section in sections
                      for widget in section.grid_slaves(column=column) if isinstance(widget, self.ttk.Label)
                      and widget.cget("text") and not str(widget.cget("textvariable"))]
            if widths:
                for section in sections:
                    section.columnconfigure(column, minsize=max(widths) + padding)

    def _install_wheel_routing(self):
        for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.window.bind_all(sequence, self._route_wheel, add="+")
            # Tk's default makes the wheel change a combobox's value while the
            # pointer passes over it; here the wheel scrolls the form instead.
            self.window.bind_class("TCombobox", sequence, self._route_wheel)

    def _route_wheel(self, event):
        """Scroll the settings form under the pointer, whichever control the pointer is on."""
        widget = event.widget
        if isinstance(widget, str):
            return None
        canvas = widget
        while canvas is not None and canvas not in self.scroll_canvases:
            canvas = getattr(canvas, "master", None)
        if canvas is None or isinstance(widget, (self.tk.Listbox, self.tk.Text)):
            return None
        top, bottom = canvas.yview()
        if top > 0 or bottom < 1:
            if event.num in (4, 5):
                steps = -1 if event.num == 4 else 1
            else:
                steps = -max(1, abs(event.delta) // 120) if event.delta > 0 else max(1, abs(event.delta) // 120)
            canvas.yview_scroll(steps * 3, "units")
        return "break"

    def _avatar_placement_controls(self, mode, parent, row):
        fields = self.fields[mode]
        size = fields["size" if mode == "avatar" else "avatar_size"]
        panel = self.ttk.Frame(parent)
        panel.grid(row=row, column=2, columnspan=3, padx=(18, 0), sticky="ew")
        panel.columnconfigure(0, weight=1)
        percent = self.tk.DoubleVar(parent, value=22)
        display = self.tk.StringVar(parent)

        def resize(value):
            size.set(f"{round(float(value)) / 100:g}")

        def refresh(*_):
            try:
                ratio = float(size.get())
                if not 0 < ratio <= 1:
                    raise ValueError
            except ValueError:
                display.set("自定")
                return
            percent.set(ratio * 100)
            display.set(f"{ratio:.1%}".replace(".0%", "%"))

        self.ttk.Scale(panel, variable=percent, from_=5, to=50, length=90, command=resize).grid(
            row=0, column=0, sticky="ew")
        self.ttk.Label(panel, textvariable=display, width=7, anchor="center").grid(row=0, column=1)
        self.ttk.Button(panel, text="预览并拖动位置…", command=lambda: self.open_avatar_layout(mode)).grid(
            row=0, column=2, padx=(4, 0))
        size.trace_add("write", refresh)
        refresh()

    def open_avatar_layout(self, mode):
        from avatar_layout import AvatarLayout
        fields = self.fields[mode]
        values = {key: var.get() for key, var in fields.items()}
        prefix = "" if mode == "avatar" else "avatar_"
        position, size = fields[prefix + "pos"], fields[prefix + "size"]
        shape = values[prefix + "shape"]
        ref = values[prefix + "ref"]
        if mode == "avatar" and avatar_driver(values["driver"]) == "video":
            ref = values["avatar_video"]

        def apply(pos, width):
            position.set(position_label(pos))
            size.set(width)

        return AvatarLayout(self.window, mode, values, ref, MATERIAL_AVATAR_SHAPES.get(shape, shape),
                            avatar_position(position.get()), size.get(), MATERIAL_AVATAR_POSITIONS, apply)

    def build_convert_tab(self):
        tk, ttk = self.tk, self.ttk
        mode = "convert"
        self.fields[mode] = {}
        toolbar, self.convert_canvas, panel = self._form_tab("PPT 转视频")
        toolbar.columnconfigure(1, weight=1)
        self.convert_model_button = ttk.Button(toolbar, text="大模型配置…", command=self.open_model_settings)
        self.convert_model_button.grid(row=0, column=0, sticky="w", padx=(0, 12))
        ttk.Label(toolbar, textvariable=self.material_model_info, style="Hint.TLabel").grid(row=0, column=1, sticky="w")
        self.pron_rules_buttons[mode] = ttk.Button(toolbar, text="配音读法规则…", command=self.open_pron_rules)
        self.pron_rules_buttons[mode].grid(row=0, column=2, sticky="e", padx=(12, 0))
        field = lambda *args, **kwargs: self._field(mode, *args, **kwargs)

        io = self._section(panel, "输入与输出", 0)
        field(io, "input", "输入 PPTX", row=0, span=True, browse="pptx")
        field(io, "stage", "生成到哪一步", CONVERT_VIDEO, row=1, choices=CONVERT_STAGES)
        ttk.Button(io, text="编辑逐页备注…", command=self.edit_input_notes).grid(
            row=1, column=2, columnspan=2, sticky="w", padx=(18, 0), pady=3)
        field(io, "output", "配音视频 MP4", row=2, span=True, browse="save")
        options = ttk.Frame(io)
        options.grid(row=3, column=1, columnspan=4, sticky="w", pady=(4, 0))
        for key, caption, default in [("subtitles", "烧录字幕", True), ("vertical", "竖屏", False),
                                      ("dry_run", "仅校对备注", False)]:
            variable = tk.BooleanVar(value=default)
            self.fields[mode][key] = variable
            ttk.Checkbutton(options, text=caption, variable=variable).pack(side="left", padx=(0, 18))
        # Share the persisted stage with the dropdown so there is only one output choice.
        self.convert_avatar_toggle = ttk.Checkbutton(
            options, text="数字人对口型", variable=self.fields[mode]["stage"],
            onvalue=CONVERT_AVATAR, offvalue=CONVERT_VIDEO)
        self.convert_avatar_toggle.pack(side="left")
        self.convert_hint = tk.StringVar()
        self._hint(io, self.convert_hint, row=4)

        speech = self._section(panel, "讲稿与配音", 1)
        field(speech, "notes_mode", "讲稿处理", "模型生成/完善讲稿", row=0, choices=PPT_NOTES_MODES)
        field(speech, "notes_words", "每页讲稿字数", "auto", row=0, column=2,
              choices=["auto", "180", "300", "500", "800"], editable=True)
        field(speech, "tts", "配音后端", "edge", row=1, choices=TTS_BACKENDS)
        field(speech, "speech_speed", "播放语速", "标准语速（1.0 倍）", row=1, column=2, choices=SPEECH_SPEEDS)
        self._voice_row(mode, speech, 2, "音色（可自定义）")
        self.convert_workers = field(speech, "workers", "并发配音数", "1", row=4, choices=["1", "2", "4", "8"])

        avatar = self.convert_avatar_section = self._section(panel, "数字人对口型（MuseTalk）", 2)
        self.convert_avatar_rows = {
            "avatar_ref": field(avatar, "avatar_ref", "参考照片 / 视频", row=0, span=True, browse="portrait"),
            "avatar_pos": field(avatar, "avatar_pos", "数字人位置", "右下角", row=1, choices=MATERIAL_AVATAR_POSITIONS),
            "avatar_shape": field(avatar, "avatar_shape", "数字人形状", "圆形", row=1, column=2,
                                  choices=MATERIAL_AVATAR_SHAPES),
            "avatar_size": field(avatar, "avatar_size", "宽度比例", "0.22", row=2),
        }
        self._avatar_placement_controls(mode, avatar, 2)

        more = self._more_section(mode, panel, 3, "显示更多设置：中间目录、渲染与编码、术语表、背景音乐、片头片尾")
        field(more, "build", "中间文件目录", row=0, span=True, browse="dir")
        field(more, "render", "渲染方式", "powerpoint" if os.name == "nt" else "soffice", row=1,
              choices=["powerpoint", "soffice"])
        field(more, "video_encoder", "视频编码", "自动（优先 GPU）", row=1, column=2, choices=VIDEO_ENCODERS)
        field(more, "cpu_threads", "视频 CPU 线程", "4", row=2, choices=["2", "4", "8"], editable=True)
        field(more, "pron_map", "术语表 JSON", row=3, span=True, browse="json")
        field(more, "bgm", "背景音乐", row=4, span=True, browse="audio")
        field(more, "intro", "片头视频", row=5, span=True, browse="video")
        field(more, "outro", "片尾视频", row=6, span=True, browse="video")
        self.fields[mode].update(self.model_fields)
        self._align_labels([io, speech, avatar, more])
        self.fields[mode]["stage"].trace_add("write", lambda *_: self.update_convert_mode())
        self.fields[mode]["dry_run"].trace_add("write", lambda *_: self.update_convert_mode())
        self.update_convert_mode()

    def build_avatar_tab(self):
        tk, ttk = self.tk, self.ttk
        mode = "avatar"
        self.fields[mode] = {}
        toolbar, self.avatar_canvas, panel = self._form_tab("数字人画中画")
        ttk.Label(toolbar, text="给已生成的讲解视频叠加数字人小窗；对口型模式使用原 PPT 的逐页配音。",
                  style="Hint.TLabel").pack(side="left")
        rows = self.avatar_rows

        def field(*args, **kwargs):
            widgets = self._field(mode, *args, **kwargs)
            rows[args[1]] = widgets
            return widgets

        io = self._section(panel, "输入与输出", 0)
        field(io, "input", "输入视频", row=0, span=True, browse="video")
        field(io, "output", "输出 MP4", row=1, span=True, browse="save")
        field(io, "build", "PPT 中间文件目录", row=2, span=True, browse="dir")

        driver = self._section(panel, "数字人", 1)
        field(driver, "driver", "驱动类型", "对口型（MuseTalk）", row=0, choices=AVATAR_DRIVERS)
        field(driver, "ref", "参考照片 / 视频", row=1, span=True, browse="any")
        field(driver, "driver_cmd", "驱动命令 / @文件", row=2, span=True)
        field(driver, "driver_cwd", "驱动工作目录", row=3, span=True, browse="dir")
        field(driver, "avatar_video", "整段数字人视频", row=4, span=True, browse="video")
        field(driver, "idle", "待机视频", row=5, span=True, browse="video")
        field(driver, "shape", "小窗形状", "circle", row=6, choices=["circle", "rounded", "rect"])
        field(driver, "pos", "默认位置", "右下角", row=6, column=2, choices=MATERIAL_AVATAR_POSITIONS)
        field(driver, "size", "小窗宽度比例", "0.22", row=7)
        self._avatar_placement_controls(mode, driver, 7)
        self.avatar_hint = tk.StringVar()
        self._hint(driver, self.avatar_hint, row=8)

        more = self._more_section(mode, panel, 2, "显示更多设置：视频编码与 CPU 线程")
        field(more, "video_encoder", "视频编码", "自动（优先 GPU）", row=0, choices=VIDEO_ENCODERS)
        field(more, "cpu_threads", "视频 CPU 线程", "4", row=0, column=2, choices=["2", "4", "8"], editable=True)
        self._align_labels([io, driver, more])
        self.fields[mode]["driver"].trace_add("write", lambda *_: self.update_avatar_mode())
        self.update_avatar_mode()

    def mode(self):
        return ("convert", "avatar", "materials")[self.tabs.index(self.tabs.select())]

    def preferences(self):
        state = self.window.state()
        return {
            "version": 1,
            "tab": self.mode(),
            "zoomed": state == "zoomed",
            "size": [self.window.winfo_width(), self.window.winfo_height()] if state == "normal" else None,
            "more": {mode: variable.get() for mode, variable in self.more_open.items()},
            "fields": {mode: {key: self.fields[mode][key].get() for key in keys if key in self.fields[mode]}
                       for mode, keys in PERSISTED_FIELDS.items()},
        }

    def apply_preferences(self, data):
        """Restore remembered choices; unknown keys and stale or invalid values are ignored."""
        if not isinstance(data, dict):
            return
        for mode, saved in (data.get("fields") or {}).items():
            if mode not in PERSISTED_FIELDS or not isinstance(saved, dict):
                continue
            # Order matters: a backend change resets its voice, so set the voice afterwards.
            for key in PERSISTED_FIELDS[mode]:
                value, variable = saved.get(key), self.fields[mode].get(key)
                if variable is None or key not in saved:
                    continue
                if isinstance(variable, self.tk.BooleanVar):
                    if isinstance(value, bool):
                        variable.set(value)
                    continue
                choices = self.field_choices.get((mode, key))
                if key in ("avatar_pos", "pos") and isinstance(value, str):
                    try:
                        variable.set(position_label(value))
                    except ValueError:
                        pass
                    continue
                if isinstance(value, str) and len(value) <= 4000 and (choices is None or value in choices):
                    variable.set(value)
        for mode, opened in (data.get("more") or {}).items():
            if mode in self.more_open and isinstance(opened, bool):
                self.more_open[mode].set(opened)
                self.toggle_more(mode)
        size = data.get("size")
        if (isinstance(size, list) and len(size) == 2 and all(isinstance(value, int) for value in size)
                and size[0] >= 600 and size[1] >= 400):
            width = min(size[0], self.window.winfo_screenwidth())
            height = min(size[1], self.window.winfo_screenheight() - 60)
            self.window.geometry(f"{width}x{height}+{max(0, (self.window.winfo_screenwidth() - width) // 2)}+"
                                 f"{max(0, (self.window.winfo_screenheight() - height - 60) // 2)}")
        if data.get("zoomed") is True and os.name == "nt":
            self.window.state("zoomed")
        if data.get("tab") in ("convert", "avatar", "materials"):
            self.tabs.select(("convert", "avatar", "materials").index(data["tab"]))

    def load_preferences(self, path=GUI_PREFERENCES_PATH):
        self.preferences_path = Path(path)
        try:
            data = json.loads(self.preferences_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        try:
            self.apply_preferences(data)
        except (self.tk.TclError, TypeError, ValueError, AttributeError):
            pass

    def save_preferences(self):
        if self.preferences_path is None:
            return
        try:
            self.preferences_path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.preferences_path.with_name(self.preferences_path.name + ".tmp")
            temporary.write_text(json.dumps(self.preferences(), ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(temporary, self.preferences_path)
        except (OSError, self.tk.TclError):
            pass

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
        mode = "materials"
        values = self.fields[mode] = dict(self.model_fields)
        toolbar, self.material_canvas, panel = self._form_tab("资料生成 PPT / 视频")
        self.material_model_panel = toolbar
        self.model_config_button = ttk.Button(toolbar, text="大模型配置…", command=self.open_model_settings)
        self.model_config_button.pack(side="left")
        self.pron_rules_buttons[mode] = ttk.Button(toolbar, text="配音读法规则…", command=self.open_pron_rules)
        self.pron_rules_buttons[mode].pack(side="right")
        ttk.Label(toolbar, textvariable=self.material_model_info, style="Hint.TLabel").pack(side="left", padx=12)
        rows = self.material_rows = {}

        def field(*args, **kwargs):
            widgets = self._field(mode, *args, **kwargs)
            rows[args[1]] = widgets
            return widgets

        io = self._section(panel, "资料与输出", 0)
        values["input"] = tk.StringVar()
        ttk.Label(io, text="输入资料（可多选）").grid(row=0, column=0, sticky="nw", padx=(0, 10), pady=3)
        self.material_list = tk.Listbox(io, height=3, selectmode="extended", exportselection=False)
        self.material_list.grid(row=0, column=1, columnspan=3, sticky="ew", pady=3)
        source_buttons = ttk.Frame(io)
        source_buttons.grid(row=0, column=4, sticky="nw", padx=(8, 0), pady=3)
        ttk.Button(source_buttons, text="添加…", command=self.add_material_sources).pack(fill="x")
        ttk.Button(source_buttons, text="移除", command=self.remove_material_sources).pack(fill="x", pady=(4, 0))
        values["input"].trace_add("write", lambda *_: self.refresh_material_sources())
        field(io, "output", "输出 PPTX（可留空）", row=1, span=True, browse="save_pptx")
        field(io, "stage", "生成到哪一步", "生成 PPT 和配音视频", row=2, choices=MATERIAL_STAGES)
        values["ocr"] = tk.BooleanVar(value=True)
        ttk.Checkbutton(io, text="图片 / 扫描 PDF 自动 OCR", variable=values["ocr"]).grid(
            row=2, column=2, columnspan=2, sticky="w", padx=(18, 0), pady=3)
        self.material_hint = tk.StringVar()
        self._hint(io, self.material_hint, row=3)

        speech = self._section(panel, "配音", 1)
        field(speech, "tts", "配音后端", "edge", row=0, choices=TTS_BACKENDS)
        field(speech, "speech_speed", "播放语速", "标准语速（1.0 倍）", row=0, column=2, choices=SPEECH_SPEEDS)
        rows["voice"] = self._voice_row(mode, speech, 1, "配音音色（可自定义）")

        avatar = self.material_avatar_section = self._section(panel, "数字人（生成视频并添加对口型数字人时使用）", 2)
        field(avatar, "avatar_ref", "数字人参考素材", row=0, span=True, browse="any")
        field(avatar, "avatar_pos", "数字人位置", "右下角", row=1, choices=MATERIAL_AVATAR_POSITIONS)
        field(avatar, "avatar_shape", "数字人形状", "圆形", row=1, column=2, choices=MATERIAL_AVATAR_SHAPES)
        field(avatar, "avatar_size", "数字人宽度比例", "0.22", row=2)
        self._avatar_placement_controls(mode, avatar, 2)

        plan = self._section(panel, "内容规划", 3)
        field(plan, "topic", "PPT 主题（可留空）", row=0, span=True)
        field(plan, "slides_mode", "页数模式", "按内容自动决定", row=1, choices=MATERIAL_PAGE_MODES)
        field(plan, "slides", "总页数", "10", row=1, column=2)
        field(plan, "notes_mode", "讲稿长度模式", "指定字数", row=2, choices=MATERIAL_NOTES_MODES)
        field(plan, "notes_words", "每页讲稿字数", "300", row=2, column=2)
        values["outline_detail"] = tk.StringVar(value="详细教学")
        self.field_choices[(mode, "outline_detail")] = list(MATERIAL_OUTLINE_DETAILS)
        ttk.Label(plan, text="讲解细度").grid(row=3, column=0, sticky="w", padx=(0, 10), pady=3)
        self.material_detail_button, self.material_detail_menu = build_outline_detail_control(plan, values["outline_detail"])
        self.material_detail_button.grid(row=3, column=1, sticky="w", pady=3)
        field(plan, "visuals", "图文示意图", "自动生成", row=3, column=2, choices=MATERIAL_VISUALS)
        field(plan, "template", "PPT 模板", DEFAULT_TEMPLATE, row=4, span=True, browse="template")
        field(plan, "english_template", "英文 PPT 模板", row=4, span=True, browse="template")

        settings = self._more_section(mode, panel, 4, "显示更多设置：受众与额外要求、工作目录、已编辑大纲、渲染与编码")
        self.material_settings_open, self.material_settings = self.more_open[mode], settings
        field(settings, "audience", "目标受众", row=0, span=True)
        field(settings, "requirements", "额外生成要求", row=1, span=True)
        field(settings, "build", "生成工作目录", row=2, span=True, browse="dir")
        field(settings, "outline", "已编辑的大纲 JSON", row=3, span=True, browse="json")
        field(settings, "render", "视频渲染方式", "powerpoint" if os.name == "nt" else "soffice", row=4,
              choices=["powerpoint", "soffice"])
        field(settings, "video_encoder", "视频编码", "自动（优先 GPU）", row=4, column=2, choices=VIDEO_ENCODERS)
        field(settings, "cpu_threads", "视频 CPU 线程", "4", row=5)
        self._align_labels([io, speech, avatar, plan, settings])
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
            ("model", "模型 ID / Azure 部署名", None),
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
        ttk.Label(body, text="填写 API 模型 ID（如 gpt-6.1-terra），不要填显示名称。密码留空保留原 Key；推理参数需模型支持。",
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
        self.toggle_more("materials")

    def update_material_mode(self):
        selection = self.fields["materials"]["stage"].get()
        stage = material_stage(selection)
        for key in ('template', 'english_template'):
            for widget in self.material_rows[key]:
                widget.grid() if (key == 'english_template') == (selection == ENGLISH_PPT_STAGE) else widget.grid_remove()
        self.material_avatar_section.grid() if stage == "avatar" else self.material_avatar_section.grid_remove()
        for key in ("avatar_ref", "avatar_pos", "avatar_size", "avatar_shape"):
            for widget in self.material_rows[key]:
                widget.grid() if stage == "avatar" else widget.grid_remove()
        naming = "输出 PPTX 留空时按大纲标题自动命名，重名自动编号。"
        self.material_hint.set(("按资料生成全英文的可编辑 PPT 和详细 Notes；英文 PPT 模板留空时使用内置英文版式。" + naming)
            if selection == ENGLISH_PPT_STAGE else {
            "outline": "先从资料生成 outline.json；编辑后可在“更多设置”中选入，再生成 PPT。",
            "ppt": "按资料生成大纲、模板页面和详细 Notes，输出可编辑 PPTX。" + naming,
            "video": "按资料生成大纲、模板 PPT 和 Notes，再自动配音并输出视频。" + naming,
            "avatar": "完成 PPT、配音视频后，按每页配音生成同步口型并叠加数字人；宽度比例 0.22 表示画面宽度的 22%。" + naming,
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
            if previous == "local" or selected not in {item["id"] for item in options}:
                selected = default_voice(backend)
        self.voice_backends[mode] = backend
        self.voice_widgets[mode].configure(values=[item["label"] for item in options],
                                           state="readonly" if backend == "local" else "normal")
        values["voice"].set(voice_label(backend, selected, self.edge_voice_catalog))
        self.voice_buttons[mode].configure(state="normal" if backend == "edge" and not self.voice_refreshing else "disabled")
        if mode == "convert":
            for widget in self.convert_workers:
                widget.grid_remove() if backend == "local" else widget.grid()
        self.voice_status[mode].set({"edge": "常用中文男女、方言和英语；可刷新在线列表。",
                                     "local": "本机 GPU 按可用显存自动并行合成讲稿片段。切回 edge 可选择在线音色。",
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
        if self.fields[mode]["tts"].get() != "edge":
            return
        if outcome.get("error"):
            self.voice_status[mode].set("刷新失败，保留现有音色。")
            self.append("音色列表刷新失败，已保留预置/现有清单：" + outcome["error"] + "\n")
        else:
            self.voice_status[mode].set(f"已读取 {len(self.edge_voice_catalog)} 个在线音色，可选择或填写自定义 ID。")

    def update_convert_mode(self):
        values = self.fields["convert"]
        review = values["dry_run"].get()
        self.convert_avatar_toggle.state(["disabled" if review else "!disabled"])
        with_avatar = convert_stage(values["stage"].get()) == "avatar" and not review
        self.convert_avatar_section.grid() if with_avatar else self.convert_avatar_section.grid_remove()
        for widgets in self.convert_avatar_rows.values():
            for widget in widgets:
                widget.grid() if with_avatar else widget.grid_remove()
        self.convert_hint.set("仅校对备注；完成后可编辑讲稿，再继续出片。" if review else
            "请在下方选择清晰的正面照片或视频。系统会保留配音视频，按逐页配音同步口型，另存为“视频名_avatar.mp4”。" if with_avatar else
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
            extensions = {"pptx": "*.pptx", "template": "*.pptx *.potx", "video": "*.mp4 *.mov *.mkv *.webm",
                          "portrait": "*.jpg *.jpeg *.png *.bmp *.tif *.tiff *.avi *.mp4 *.mov *.flv *.mkv",
                          "audio": "*.mp3 *.wav *.m4a", "json": "*.json"}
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
        self.save_preferences()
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
        self._poll_job = self.window.after(100, self.poll)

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
            action = "打开数字人成片" if artifact["key"] == "avatar" else "打开"
            self.ttk.Button(panel, text=action, command=lambda path=artifact["path"]: self.open_path(path)).grid(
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
            values["stage"].set(CONVERT_VIDEO)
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
        self.save_preferences()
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
    app.load_preferences()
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
