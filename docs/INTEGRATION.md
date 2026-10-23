# PPT 生成与视频流水线接口

## 资料创作总入口

新增 `materials2video.py` CLI 与 `authoring.workflow.run_workflow()`：本地资料 → 模型大纲 → 模板页面与详细 Notes → PPTX → 现有视频 / 数字人流水线。桌面“资料生成 PPT / 视频”使用独立子进程调用同一个入口，用户参数和缓存行为一致。完整用法见 [AUTHORING.md](AUTHORING.md)。

```python
from authoring.workflow import run_workflow

result = run_workflow(
    ["materials/source.md", "materials/reference.pdf"],
    "outputs/course.pptx",
    template=r"F:\BaiduSyncdisk\自媒体素材\PPT模板\PPT-Template-XHS-CN-v5.pptx",
    stage="video",
    slide_count=10,
    notes_words=300,
    video_options={"render": "powerpoint", "subtitles": True},
)
print(result["pptx"], result["video"], result["video_result"]["build"])
```

`output` 可省略或传 `None`，默认在 `output_dir`（默认项目 `outputs/`）按大纲标题命名；显式提供时须为 `.pptx`。同名其他任务自动编号，显式自定义视频路径若已属于其他任务会在模型调用前拒绝覆盖。自动命名的工作状态保存在 `outputs/.authoring/jobs/`，应读取返回结果中的真实路径，不自行拼接输入文件名。

`stage` 为 `outline/ppt/video/avatar`；默认 `video`。`work_dir` 保存资料创作产物，`video_options["build"]` 保存视频音频与时间轴。数字人通过 `avatar_options` 的 `pos/size/shape` 等参数配置，并使用视频阶段实际返回的 build；API 内通过 argv 调用 `avatar_pip.py`，不经过 shell。

`visuals="auto"` 为默认：大纲规划图示类型，再生成带来源的 `visual` 数据，支持 `architecture/flow/sequence/comparison/image`。`visuals="off"` 保留文字路线。来源图片收集到 `assets.json`，模型只能使用登记的 `asset_id`，不能传任意文件路径或可执行代码。生成结果包含 `visual_count` 与 `assets` 清单路径。CLI `--result` 指定成功结果 JSON，桌面界面据此打开标题命名的实际产物。

`slide_count=None` 让模型按内容规划 1–100 页；传入整数固定为对应页数，省略保持默认 10。成功结果的 `slide_count` 始终是实际页数。CLI 对应 `--slides auto`，GUI 对应“页数模式 → 按内容自动决定”。固定/自动模式分别缓存，导入的大纲以其实际页数为准。

`notes_words=None` 开启讲稿按页内容自适应，CLI 对应 `--notes-words auto`，GUI 对应“讲稿长度模式 → 按页内容自适应”。先生成实际页面内容，再调用本项目活动模型，结合相邻页面与上一页讲稿写 Notes；页面内容和讲稿分别缓存。传入 60–3000 的整数保留固定目标字数，省略默认 300，两种模式均通过纯文本和控制标记校验。PPT 阶段以后的结果含 `notes_char_counts`，记录各页实际字符数。

默认 `use_landppt=False`、`master_root=None`。`model_config=None` 使用本项目 `.settings/model.json`，大纲、页面与讲稿共用其中的活动模型；`llm_overrides` 为本次明确覆盖。模板填充及内置模板由本项目渲染，不需要其他项目目录。任务文件仅保存 `LLMConfig.public_config()`，不保存 Key。

成功返回 `status="complete"` 及阶段对应路径；失败抛异常，工作目录 `result.json` 标记 `failed`，保留已验证大纲、页面和已完成输出。缓存签名涵盖完整来源、模板内容、公开模型设置、生成约束和大纲，逐页成功后即保存。

| 模块 | 接口 |
|---|---|
| `authoring.sources` | `extract_source()` / `extract_sources()` 返回 `SourceDocument`；`.sections` 为带 `id/locator/text` 的 `SourceChunk`，均可 `.to_dict()` |
| `authoring.assets` | `collect_assets(documents, output_dir)` 提取、核验来源图片，并关联 `source_refs/asset_ids` |
| `authoring.settings` | `load_public_settings()`、`save_model_settings()`、`load_model_config()`、`test_connection()`；项目独立配置与安全密钥存储 |
| `authoring.llm` | `LLMConfig.from_mapping()` 校验配置；`LLMClient.generate_json()` 实际调用并有限次数修复结构化输出 |
| `authoring.planning` | `Planner.generate_outline()`、`generate_slide()`、`generate_slide_content()`、`generate_notes()`；校验来源、图示及讲稿，可用 `content_validator` 在生成 Notes 前检查实际版面 |
| `authoring.templates` | `inspect_template()` 提取可用布局及容量，不将模板示例事实传给模型 |
| `authoring.render` | `render_deck(..., assets=登记表, document_title=大纲标题, progress=日志回调)` 原子输出可编辑 PPTX，每页附带 Notes；发布前检查本机字体与 PPT Master 包结构，结构错误时保留原文件 |
| `authoring.text_metrics` | `TextMeasure(字体, 东亚字体, bold)` 按已安装字形返回文字宽度（em）；`shape_measure()` 解析文本框实际字体；`missing_fonts(deck)` 列出未安装字体及页码 |
| `authoring.visuals` | 有界图示数据转原生图形/箭头或 PPT Master SVG，图示内容进入讲稿上下文 |
| `authoring.output_paths` | 按标题预留输出文件组，防止不同任务抢占相同文件名 |
| `authoring.workflow` | `run_workflow()` 负责阶段、缓存、产物、输入保护及下游衔接 |
| `authoring.ppt_notes` | `read_ppt_notes()`、`save_ppt_notes()`、`enhance_ppt_notes()`；已有 PPT 备注读取、手工保存及模型增强 |
| `video_encoding` | 实际验证 NVENC、选择编码参数、限制 CPU 线程、在 auto 模式运行失败时回退一次 |

原 PPT 转视频 API 与 JSON 任务结构保留，新增 Notes 和模型参数可选。

## 独立模型配置 API

```python
from authoring.settings import load_model_config, load_public_settings, save_model_settings, test_connection

# COURSE_LLM_KEY 需事先设置；只保存环境变量名，不保存其明文值。
save_model_settings({
    "provider": "openai",
    "model": "your-model",
    "base_url": "https://your-service.example/v1",
    "api_key_env": "COURSE_LLM_KEY",
    "max_tokens": 8192,
    "temperature": 0.4,
    "timeout": 600,
})
config = load_model_config()
print(test_connection(config)["message"])
```

四个设置函数使用 `config_path` 指定配置文件，省略使用 `DEFAULT_CONFIG_PATH`。`load_public_settings()` 返回公共字段以及 `configured/has_api_key/key_storage/config_path`，不会解密或返回密钥；不存在文件时返回可填写的默认表单。

`save_model_settings(values, api_key=None, clear_key=False, config_path=None)` 原子保存。通过 `api_key` 参数传入新密钥时使用 Windows DPAPI 加密，空密码保留旧密钥，`clear_key=True` 清除加密记录；也可仅指定 `values["api_key_env"]`。公共 `values` 中不能放明文 `api_key`。加密密钥绑定当前 Windows 用户，不能在其他用户下直接解密；没有 DPAPI 的系统使用显式环境变量。

`load_model_config(overrides=None, config_path=None)` 返回可请求的 `LLMConfig`，本次覆盖不修改保存文件。密钥优先级为本次明确 Key、明确环境变量、保存的密钥配置；不隐式读取其他项目或遗留的 `OPENAI_*`。`test_connection(config)` 实际发送小型 JSON 生成请求，返回 `ok/provider/model/message/elapsed_seconds`；GUI 在后台线程调用。

`materials2video.py` 与 `ppt2video.py` 共用 `authoring.model_options.add_model_arguments()` 和 `model_overrides()`，CLI 参数为 `--model-config`、`--provider`、`--model`、`--base-url`、`--api-key-env`、`--responses/--no-responses`、`--max-tokens`、`--temperature`、`--model-timeout`、`--reasoning/--no-reasoning`、`--reasoning-effort`。

## 可选 PPT Master 桥接与开发参考

视觉规划与原生导出的开发参考为 `F:\Projects\ppt-master\skills\ppt-master\scripts\svg_to_pptx.py` 等源码；相关许可证见 [AUTHORING.md](AUTHORING.md#开发参考与许可证)。这些目录不是默认创作流程的运行前提。

需要接入已有外部项目时，`ppt_master_bridge.py` 可复用完成的 PPTX 及其备注；也可明确提供上游目录，通过其检查和导出入口重新生成。参考目录不被修改。其导出约定是 `exports/*.pptx`、`notes/<svg-stem>.md`；Quick 导出须明确开启 `--with-notes`。`render_deck(..., master_root=...)` 的外部导出也只在明确指定时启用；本项目内置的 PPT Master 副本（6.7.3）可直接作为 `master_root` 使用。该路线导出后按本项目原文逐页写回 Notes，不使用上游的 Markdown 转换，控制标记、`# 来源` 注释行和 `__init__` 等标识符都保持不变。

导入一个已有成品并校对：

```powershell
.venv\Scripts\python.exe ppt_master_bridge.py F:\work\my-ppt-project --deck exports\lecture.pptx --destination imports\lecture -- --dry-run
```

从已通过 PPT Master 最终检查的项目重新导出，再出片：

```powershell
.venv\Scripts\python.exe ppt_master_bridge.py F:\work\my-ppt-project --destination imports\lecture --export --ppt-master-root F:\try\ppt-master --ppt-master-python F:\path\to\python.exe -- --render powerpoint --subtitles
```

Quick 项目另加 `--quick`；只要 PPTX 时加 `--prepare-only`。`--ppt-master-python` 指向已安装上游所需依赖的解释器。导出在接入目录的临时项目副本中运行，保留上游最终质量门槛，失败会直接报错，不能拿一个未验证 SVG 目录冒充完成项目。接入目录必须在源项目之外。

已有 PPT Master 项目的导入、再导出方式继续保留。需要从资料进行内容创作时使用本页新增总入口，可先停在 `outline` 或 `ppt` 阶段校对，再继续出片。`any2video_adapter.py` 仍负责既有 PPTX 的 JSON / Python 接入；其他应用可直接调用 `run_workflow()` 接入完整资料生成能力。

旧调用明确设置 `use_landppt=True` 时仍可使用 `load_landppt_config()` 兼容迁移来源；默认运行不读取它。新调用应使用 `authoring.settings` 与本项目配置文件。

## Python

`ppt2video.pipeline_args(config)` 验证并补默认值。`ppt2video.run_pipeline(config, **overrides)` 运行完整流水线，失败抛异常。

`config` 可以是 dict 或 argparse.Namespace，字段名与 CLI dest 相同，如 `tts_workers`、`preset_vertical`、`lead_in`。`size` 可用 `"1920x1080"` 或二元组。`dry_run=True` 返回 `review/build/duration/dry_run`；完整转换返回视频、字幕、时间轴、章节及封面清单路径。

PPT 入口新增 `stage="video"|"avatar"`，默认 `video`，与资料入口的四阶段区分。`avatar` 在配音视频完成后自动调用 MuseTalk：`avatar_ref` 指定人物素材，`avatar_pos` 为 `br/bl/tr/tl`，`avatar_shape` 为 `circle/rounded/rect`，`avatar_size` 默认 `0.22`。`output` 继续表示基础配音视频；`avatar_output` 可指定数字人视频，默认 `<基础视频名>_avatar.mp4`。

CLI / API 的 `notes_mode` 默认 `keep`，直接使用现有 Notes；GUI 默认 `enhance`。`enhance` 实际调用项目模型完善讲稿，`missing` 只补缺失讲稿；`notes_words=None` 按页自适应，整数支持 60–3000。`notes_requirements/notes_audience/model_config` 及共享模型覆盖参数可一并传入。

```python
import ppt2video

result = ppt2video.run_pipeline({
    "pptx": "deck.pptx",
    "notes_mode": "enhance",
    "notes_words": None,
    "render": "powerpoint",
    "subtitles": True,
})
print(result["pptx"], result["output"])
```

增强模式将新 Notes 写入视频 build 内的 `<输入名>_notes.pptx` 副本，返回 `pptx/source_pptx/notes_generation`；原始 PPT 保留。`dry_run=True` 配合增强仍会调用模型，只跳过 TTS/视频阶段。

```python
from any2video_adapter import convert_pptx

result = convert_pptx(
    "deck.pptx", stage="avatar", notes_mode="keep", render="powerpoint",
    output="outputs/lecture.mp4", avatar_ref="portrait.jpg",
    avatar_pos="br", avatar_size=0.22, avatar_shape="circle",
    video_encoder="auto", cpu_threads=4,
    subtitles=True,
)
print(result["pptx"], result["video"], result["avatar"])
```

`avatar_size` 支持正数比例值或驱动字符串语法，例如 `"0.22"`、`"0.3x0.17"`、`"420x236"`；实际小窗与边距须能放入最终画布。数字人成功结果包含 `status="complete"/stage="avatar"/pptx/source_pptx/video/output/avatar/avatar_log`，其中 `video` 与 `output` 均指主配音视频。

状态保存为视频 `build/result.json`，数字人日志为 `build/avatar.log`。数字人失败时状态标记 `failed`、`failed_stage="avatar"` 并保存错误和日志路径；主视频、WAV、时间轴及片段缓存保留，API 仍抛出异常。再次调用可命中逐页配音与口型缓存，整体视频合成不保证跳过；`force=True` 同时强制重建配音与数字人片段缓存。`dry_run=True` 优先结束于校对，无需 `avatar_ref`，不会运行 TTS 或数字人。

## 编码策略与线程参数

PPT、资料、数字人 CLI 共用 `--video-encoder auto|nvenc|cpu` 与 `--cpu-threads 1..32`，默认分别为 `auto`、4。字典/JSON 参数名为 `video_encoder`、`cpu_threads`，线程数是整数。`ppt2video` 的完整数字人阶段会继续传递这两个参数；资料 CLI 将它们同时写入视频和数字人参数。直接调用 `run_workflow()` 时，分别在 `video_options` 与 `avatar_options` 填写覆盖。

`video_encoding.select_video_encoder()` 通过单帧编码验证 NVENC，而非只看 FFmpeg 是否列出该编码器。`run_video_encode()` 在 `auto` 运行失败时最多再执行一次 CPU 编码；显式 `nvenc` 报错，不暗中改变选择。解码、普通/复杂滤镜和 CPU 编码分别应用线程限制，因此进程总线程数可能大于 `cpu_threads`。

静态 PPT 主合成的 `preset="medium"` 对 NVENC 使用内部 `p1`，CPU 仍为 `medium`。显式 `p1–p7` 锁定 GPU 值，其他预置与动态素材使用既有映射；CPU 回退时映射到对应 x264 预置。NVENC 以请求的质量数字作为 CQ，x264 使用 CRF，两者不等价。`crf=0` 的 auto 模式保留 x264 无损语义，显式 nvenc 与此组合会报错；小尺寸等兼容场景也可能选择 CPU。

PPT 主视频、片头片尾规范化、拼接与数字人归一化/黑场/待机/最终合成均使用共享策略。数字人片段中途回退时，从原素材或原始口型缓存重编前序片段，避免 concat 混入不同编码参数。CPU 滤镜仍保留；实验性的全幅 CUDA 合成没有进入生产。性能取舍和已有基准见 [PERFORMANCE.md](PERFORMANCE.md)。

MuseTalk 的 CUDA VAE 后处理只改变像素量化和传输阶段，不改变模型源码。`musetalk_fast.py` 哈希仍进入缓存标识，更新后会创建新签名的片段缓存，旧缓存不删除；不能把这一步的微基准速度比视作完整视频吞吐量。

## Notes 读取与人工编辑 API

```python
from authoring.ppt_notes import read_ppt_notes, save_ppt_notes, enhance_ppt_notes
from authoring.settings import load_model_config

# 可只生成 Notes 副本，不配音。
result = enhance_ppt_notes("deck.pptx", "deck_notes.pptx", config=load_model_config(),
                           mode="enhance", notes_words=None)
pages = read_ppt_notes(result["pptx"])
saved = save_ppt_notes(result["pptx"], {1: "校对后的第一页面讲稿。"}, output="deck_edited.pptx")
```

页码为 1-based。`read_ppt_notes()` 返回 `index/title/notes/hidden`；`save_ppt_notes(source, edits, output=None)` 只修改指定页 Notes，`output=None` 是显式保存到当前文件，传入路径则另存。增强函数要求独立输出，保护原稿及已有不属于本任务的文件，并保留 Notes 中的控制标记和注释。

GUI 的编辑器由此 API 实现。保存并继续后，转换页使用 `notes_mode=keep`、已保存 PPT 路径，并清空旧 output/build 和高级参数；在转换页发起编辑时保留当前 `video/avatar` 阶段和数字人设置。如果用 Python 继续人工校对稿，也应将 `notes_mode` 设为 `keep`。

音色选择与模型设置独立。`tts_voices.voice_options(backend)` 提供各后端的显示标签和实际 ID，`voice_id()` 把显示标签转成后端 ID，`fetch_edge_voices()` 读取 Edge 在线目录，应从后台线程调用。TTS 密钥按原配音后端配置，不复用本项目大模型密钥。

PowerPoint COM 应从正确初始化的线程调用；桌面 GUI 用独立 Python 进程执行 CLI。并发 TTS 在渲染之后进行，不能同时用多个线程操作同一个 PowerPoint 实例。

## JSON 任务

```json
{
  "pptx": "slides/deck.pptx",
  "options": {
    "render": "powerpoint",
    "output": "output/lecture.mp4",
    "build": "cache/lecture_build",
    "stage": "avatar",
    "notes_mode": "keep",
    "avatar_ref": "people/portrait.jpg",
    "avatar_pos": "br",
    "avatar_size": 0.22,
    "avatar_shape": "circle",
    "avatar_output": "output/lecture_avatar.mp4",
    "tts": "edge",
    "tts_workers": 2,
    "video_encoder": "auto",
    "cpu_threads": 4,
    "subtitles": true
  }
}
```

任务中的路径相对任务文件解析，包括 `avatar_ref/avatar_output/model_config`；`tts_cmd` 的 `@文件` 也相对任务文件。只需要配音视频时将 `stage` 设为 `video` 或省略，并可省略数字人字段。未知参数、重复输入字段被拒绝。结果 JSON 使用绝对路径。运行日志打印到 stdout；需要机器解析时读取 `--result` 指定的 JSON 文件。

## 时间轴契约

`timeline.json` 是按时间排列的数组。每项包含 `kind`（slide/intro/outro）、`start`、`duration`、`audio`、`has_speech`、`avatar`。正文另有 `slide/title/image/steps/step_source/cues`。所有时间以最终视频起点为零；路径相对 build。

`steps` 每项含 `step/image/start/duration`；`cues` 每条是 `[start,end,text]`。片头片尾使用 `avatar=off`。第三方数字人驱动输入的是对应时段的 WAV，输出片段统一帧率后拼成连续轨；不能再次按片头时长偏移时间轴。
