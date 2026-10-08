# ppt2video 设计说明

面向维护者：为什么这样做、哪里容易踩坑、下一步往哪改。用户向说明见 `README.md`。

## 目标与非目标

目标：

- 输入一份已经写好备注的 PPTX，不改内容、不重新生成版式，直接得到可发布的讲解视频。
- 每一步的中间产物都可检查、可复用（页面图、每页音频、字幕、时间轴），出错能定位到页。
- 单文件、少依赖、跨平台（Linux / macOS / Windows），能嵌进更大的流水线（如 any2video）。

非目标：

- 不保留 PPT 动画与切换（静态渲染路线的根本限制）。
- 不做数字人、B-roll、镜头运动；这些放在后处理阶段（见路线图）。
- 不负责写口播稿；备注就是口播稿。

## 流水线与中间产物

| 阶段 | 实现 | 产物（`<deck>_build/`） |
|---|---|---|
| 1 读备注 | `python-pptx`，`slide.notes_slide.notes_text_frame.text`；`slide._element.get("show") == "0"` 判隐藏页 | `notes_review.md` |
| 2 渲染 | `soffice --headless --convert-to pdf` → `pdftoppm -scale-to <长边>`（无 poppler 时 PyMuPDF）；或 Windows `PowerPoint.Application` 逐页 `Slide.Export(..., "PNG", w, h)` | `<deck>.pdf`、`slides/slide-NNN.png` |
| 3 TTS | 每个文本段一次请求；`EdgeTTS` 用 `boundary="WordBoundary"` 收集逐词时间；按 `sha1(后端签名 + 文本)` 缓存 | `tts_cache/<key>.mp3|.json` |
| 4 字幕 | 先切句再均衡拆分；用逐词时间戳把每条字幕映射到时间；无时间戳时按字数比例 | `subs.srt`（复制为 `<deck>.srt`） |
| 5 每页音频 | 各段转 48 kHz 立体声 wav → `concat` → `adelay`(lead-in) → `apad`(lead-out / `[dur=]` 保底) | `audio/slide_NNN.wav` |
| 6 合成 | 图片走 concat demuxer（`file` + `duration`），音频走 concat demuxer，一次 `libx264 -tune stillimage` 编码；可选 `subtitles` 滤镜和 BGM `amix` | `video_list.txt`、`audio_list.txt`、`full_audio.wav`、`timeline.json` |

## 关键决策

**一次编码而不是逐页编码再拼接。** 每页图片只有一帧，用 concat demuxer 的 `duration` 指令给时长，再 `fps=25` 滤镜补成恒定帧率；视频时长严格等于音频时长之和，不会出现逐页编码再 `-c copy` 拼接时的时间戳缝隙。代价是中途失败要整体重跑，但 TTS 有缓存，重跑成本主要是编码时间。

**所有音频先统一成 48 kHz 立体声 wav。** edge-tts 给的是 24 kHz 单声道 mp3，不同后端格式不一；统一后 `concat` 滤镜和 concat demuxer 都不会因参数不同报错，`ffprobe` 读 wav 时长也是精确的（mp3 的时长是估算值）。

**字幕文本与配音文本分离。** 术语表只作用于送给 TTS 的字符串，字幕显示原文。为了让逐词时间戳仍能对回字幕，先把显示文本切成字幕条，再对每条做替换，TTS 文本 = 替换后各条用空格拼接；这样每条字幕在 TTS 文本中的区间是已知的，用词边界与区间的重叠即可定时。

**均衡拆分长句。** 早期版本从左到右贪心切，常留下一两个字的尾巴（"……本次事务结" / "束。"）。现在按 `ceil(宽度 / 最大宽度)` 决定段数，每段在理想宽度 ±35% 窗口内优先找逗号、其次空格、最后硬切。

**隐藏页对齐。** LibreOffice 导 PDF 会丢弃隐藏页，PowerPoint 导出不会。渲染页数等于总页数就按全部对齐，等于可见页数就按可见页对齐，其他情况直接报错，避免图文错位悄悄混进成片。

**ffmpeg 滤镜内不出现绝对路径。** 最终合成命令在 build 目录下执行，`subtitles=subs.srt` 等都是相对路径，绕开 Windows 盘符冒号、空格、方括号在 filtergraph 里的转义问题；输入文件路径只作为命令行参数传递，不进滤镜字符串。

**`cmd` 后端的占位符替换在分词之后。** 先 `shlex.split` 模板，再对每个 token 替换 `{text}` 等占位符，带空格的文本不会被拆成多个参数；同时提供 `{text_file}` 供不方便传长文本的 CLI 使用。

## 已知限制与坑

- edge-tts 是非官方接口，偶发 403 / 无音频；脚本重试 3 次，连续失败会报出页号。大批量跑建议错峰或改本地 TTS。
- edge-tts 对 `<`、`&` 等字符内部已做转义，但 SSML 不可用，停顿只能靠 `[pause=]` 拼静音实现。
- `amix ... normalize=0` 需要 ffmpeg ≥ 4.4；更老的版本去掉该参数后人声会被衰减一半。
- `subtitles` 滤镜依赖 libass 与系统字体；字体名写错不会报错，只会回退到默认字体。
- PyMuPDF 栅格化路径只在没有 `pdftoppm` 时启用，二者输出尺寸可能相差 1 px，最终都经 `scale + pad` 归一。
- 4:3 的 PPT 输出到 16:9 画幅时左右补黑边；想满屏请改 `--size 1440x1080`。

## 路线图（候选迭代，按价值排序）

1. **页内分步**：备注里加 `[next]`，把一页按动画步骤拆成多张导出图（PowerPoint COM 可逐步导出），实现"逐条出现"的效果。
2. **数字人画中画**：用每页 wav 驱动 MuseTalk / LatentSync / Duix.Avatar 生成口型视频，再 `overlay` 到右下角；保持主流水线不变，作为后处理脚本。
3. **片头 / 片尾视频拼接**：`--intro intro.mp4 --outro outro.mp4`，统一转码后 concat。
4. **竖屏预设**：`--preset-vertical` 输出 1080x1920，页面居上、字幕居中、下方留品牌区，适配小红书 / 抖音。
5. **并发 TTS**：`--tts-workers N`，edge 后端限 2，本地后端可更高。
6. **多音字与韵律**：`--pron-map` 支持拼音标注（Azure 语音 SSML `<phoneme>`），或接入 Azure 官方 TTS 后端。
7. **章节文件**：从 `timeline.json` 导出 YouTube / B 站章节时间戳和封面候选帧。
8. **与 any2video 集成**：把 `build_slide_audio` / `compose` 抽成可 import 的函数，any2video 的 PPT-v3 产物直接复用。
9. **GUI / 拖拽**：极简 Tk 或 Web 页面，面向不开终端的使用者。

每次迭代：改 `ppt2video.py` → 补/改 `tests/` → 跑 `python -m unittest discover -s tests -t .` → 按 `docs/TESTING.md` 做一次人工验收 → 更新 `CHANGELOG.md` 与 `__version__`。
