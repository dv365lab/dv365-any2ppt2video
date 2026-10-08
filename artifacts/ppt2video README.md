# ppt2video —— 把带备注的 PPT 一键做成讲解视频

读取 PPTX 每页备注（Notes）→ TTS 配音 → FFmpeg 合成 1080p MP4，顺带产出 SRT 字幕和口播稿校对表。单文件 Python 脚本，不依赖任何在线平台账号。

```
deck.pptx ──► 备注解析 ──► 页面渲染(PNG) ──► TTS(每页) ──► 每页音频(留白/停顿) ──► FFmpeg 一次编码 ──► deck.mp4
                 │                                 │                                              ├─► deck.srt
                 └─► notes_review.md               └─► tts_cache/（文本哈希缓存）                 └─► timeline.json
```

适用：技术讲解、微课、公众号配套视频；每页备注就是口播稿。不适用：需要保留 PPT 动画和切换效果的场景（见 [已知限制](#已知限制)）。

## 安装

```bash
pip install -r requirements.txt            # python-pptx、edge-tts
```

系统工具：

| 工具 | 用途 | 安装 |
|---|---|---|
| ffmpeg / ffprobe | 音频处理、视频编码、字幕烧录 | Ubuntu `apt install ffmpeg`；macOS `brew install ffmpeg`；Windows 下载后加入 PATH |
| LibreOffice (soffice) | PPTX → PDF | `apt install libreoffice-impress` / `brew install --cask libreoffice` / 官网安装包 |
| poppler (pdftoppm) 或 PyMuPDF | PDF → PNG | `apt install poppler-utils` / `brew install poppler`；Windows 建议 `pip install pymupdf` |
| PowerPoint + pywin32（可选，仅 Windows） | 用 PowerPoint 本体导出页面，字体与效果还原度最高 | `pip install pywin32`，运行时加 `--render powerpoint` |

Linux 渲染中文需要系统有中文字体（如 `fonts-noto-cjk`），否则页面会跑版。

## 快速开始

```bash
python ppt2video.py deck.pptx --dry-run                       # 1. 先看校对表，确认每页口播和预估时长
python ppt2video.py deck.pptx --subtitles --bgm bgm.mp3       # 2. 出片：烧字幕 + 背景音乐
python ppt2video.py deck.pptx --voice zh-CN-YunjianNeural --rate +8%
python ppt2video.py --list-voices                             # 查看 edge-tts 中文音色
python ppt2video.py deck.pptx --max-slides 3                  # 只跑前 3 页，快速试效果
```

输出：`deck.mp4`、`deck.srt`，以及 `deck_build/` 目录（`notes_review.md` 校对表、`timeline.json` 时间轴、`slides/` 页面图、`audio/` 每页音频、`tts_cache/` 配音缓存）。改了几页备注再跑，只会重新配那几页。

## 备注里的控制标记

| 写法 | 含义 |
|---|---|
| `# 任意文字` | 以 `#` 开头的行是给人看的提示，不朗读 |
| `[skip]` | 本页不进视频 |
| `[dur=6]` | 无口播页停留 6 秒；有口播页保证总时长不少于 6 秒 |
| `[pause=1.2]` | 在该位置插入 1.2 秒停顿 |

没有备注的页默认停留 `--silent-dur`（4 秒）。隐藏页默认不进视频。

## TTS 后端

| `--tts` | 说明 | 字幕时间 |
|---|---|---|
| `edge`（默认） | 微软 edge-tts，免费、无需 key，默认音色 `zh-CN-YunxiNeural` | 逐词时间戳对齐，最准 |
| `openai` | 任何兼容 `POST /v1/audio/speech` 的服务：OpenAI、本地 CosyVoice / GPT-SoVITS / Kokoro 网关。`--tts-url --tts-model --voice`，key 读 `--tts-key` 或环境变量 `TTS_API_KEY` / `OPENAI_API_KEY` | 按字数比例分配 |
| `cmd` | 任意命令行，模板占位符 `{text} {text_file} {out} {voice}`，用 `--tts-ext` 指定产物扩展名。例：macOS `--tts cmd --tts-ext aiff --tts-cmd "say -v Tingting -o {out} -f {text_file}"` | 按字数比例分配 |

## 术语读法表

TTS 遇到 `UVM`、`AXI`、`PCIe` 这类缩写常常读成奇怪的单词。脚本内置一张逐字母读法表（见 `ppt2video.py` 的 `DEFAULT_PRON_MAP`），替换只影响配音，字幕仍显示原文。

```bash
python ppt2video.py deck.pptx --pron-map terms.example.json   # 追加/覆盖自定义读法
python ppt2video.py deck.pptx --no-default-pron               # 关闭内置表
```

映射按整词匹配，`IPv6`、`MAXIMUM` 这类不会被误替换。

## 常用参数

| 参数 | 默认 | 说明 |
|---|---|---|
| `--size` | `1920x1080` | 输出分辨率，页面等比缩放并补黑边 |
| `--fps` / `--crf` / `--preset` | `25` / `20` / `medium` | 编码参数 |
| `--lead-in` / `--lead-out` | `0.5` / `0.8` | 每页开口前、说完后的留白秒数 |
| `--silent-dur` | `4` | 无备注页停留秒数 |
| `--subtitles` | 关 | 烧字幕进视频（SRT 文件总会生成） |
| `--sub-max-len` / `--sub-size` / `--sub-font` / `--sub-margin` | `22` / `16` / 按系统 / `40` | 字幕每条最大宽度（汉字 1、半角 0.5）、字号、字体、底边距 |
| `--bgm` / `--bgm-volume` | 无 / `0.12` | 背景音乐，自动循环、淡入淡出 |
| `--render` | `soffice` | `powerpoint` 仅 Windows |
| `--include-hidden` | 关 | 隐藏页也进视频（LibreOffice 渲染通常拿不到隐藏页） |
| `--force` | 关 | 忽略 TTS 缓存，全部重新配音 |
| `--verbose` | 关 | 打印每条外部命令和 ffmpeg 输出 |

## 已知限制

- 页面是静态渲染，PPT 动画、切换、嵌入视频都会丢。要保留动画只能用 PowerPoint 自带的「录制 + 导出视频」。
- `.ppt` 旧格式不支持，先另存为 `.pptx`。
- edge-tts 走微软在线服务，偶发限流会自动重试 3 次；离线场景用 `openai` 或 `cmd` 后端接本地模型。
- LibreOffice 渲染与 PowerPoint 存在字体、行距差异，正式出片前看一眼 `deck_build/slides/`。

## 常见问题

**中文变方块或排版错位** — Linux 缺字体，装 `fonts-noto-cjk` 或 PPT 用到的字体；Windows 用 `--render powerpoint`。

**提示页数不一致** — LibreOffice 导 PDF 会丢掉隐藏页，脚本会自动按可见页对齐；仍失败时用 `--verbose` 看渲染输出。

**某个词读错** — 加到 `--pron-map` 的 JSON 里，例如 `{"Xcelium": "艾克西利姆"}`。

**字幕某条太长/太短** — 调 `--sub-max-len`；备注里的换行会被当成句子边界，可以用换行手动控制断句。

**想用自己的声音** — 把 CosyVoice / GPT-SoVITS 起成 OpenAI 兼容服务后用 `--tts openai`，或用 `--tts cmd` 直接调它们的 CLI。

## 测试

```bash
python -m unittest discover -s tests -t . -v
```

23 个用例：备注解析、字幕切分、术语替换、字幕对齐等纯函数测试，加一个用 ffmpeg 正弦波代替 TTS 的端到端冒烟测试（不联网，约 5 秒；缺 ffmpeg/LibreOffice 时自动跳过）。`tests/make_sample_pptx.py` 生成 7 页样例 PPT，覆盖所有标记与边界情况。

## 仓库结构

```
ppt2video.py            主脚本（单文件）
terms.example.json      术语读法表示例
requirements.txt
tests/                  单元测试 + 端到端冒烟测试 + 样例 PPT 生成器
examples/               样例 PPT、对应产出的 SRT 和校对表
docs/DESIGN.md          架构、关键决策、已知限制、路线图
docs/TESTING.md         出片前的人工验收清单
CHANGELOG.md
```
