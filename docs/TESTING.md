# 测试与验收

## 自动测试

```powershell
.venv\Scripts\python.exe -m unittest discover -s tests -t . -v
```

测试依赖 `requirements.txt` 和 FFmpeg/ffprobe，无需 GPU 或外部模型服务；HTTP 契约使用本机回环服务。FFmpeg 缺失时端到端测试会明确跳过，此时不能宣称完整验收。测试名称与本次运行计数以 [VERIFICATION.md](VERIFICATION.md) 为准。

- 备注/分步：注释、skip、隐藏页、pause、dur、空步骤、三种显示来源和 XML 副本。
- 字幕/配音：读法不改字幕、音素 SSML 转义、短音频不越界、缓存并发与损坏恢复、命令引号/BOM。
- 全局读法：合法/非法十六进制、前导零与 A–F、自动缩写与大小写覆盖、正则分组替换/逐字符模式、无链式替换、每段重新读取及仅变更读法时更新缓存、规则文件保护、字幕标记完整与展开文本估时。真实 Edge 时间戳另验证 I/O/M/M/U、A/X/I 与十六进制每位。
- 合成：测试音替代 TTS，XML 测试渲染替代 Office；真实 FFmpeg 检查片头片尾、无声视频、BGM、字幕、章节、封面和总时长。
- 数字人：真实 FFmpeg 像素与帧数检查圆/圆角/矩形、抠像、关闭、换位、缓存、待机、连续轨和短音频。
- GUI/接入：命令参数、中文空格路径、任务清单、PPT Master 多导出选择；Tk 初始化另作本机检查。
- 内置 MuseTalk：自动发现环境、模型缺失提示、逐页音频参数、缓存失效、对子进程隔离缓存环境，以及 GUI 默认对口型与模式切换。
- PPT 一键数字人：GUI 两个阶段与人物参数显隐、校对优先、中文空格路径、JSON 相对路径、旧失败结果不冒充完成；模型 Notes 副本进入实际渲染与配音、提前输入冲突校验、数字人失败保留主视频/WAV与旧成片、重跑复用配音缓存。编辑器打开后切换主页签也不能丢失已选 avatar 阶段。
- GPU 编码：单帧探测调用与缓存、NVENC 不可用或运行失败回退、强制模式错误、CPU 线程范围、小尺寸与 CRF 0 兼容、静态默认 GPU p1 与 CPU medium 分离、片段中途降级后从原素材统一重编、GUI/资料两阶段传参。普通回归使用 mock NVENC 与真实 CPU 小视频，实际 GPU 性能另测。
- CUDA VAE 后处理：主环境只运行作用域与兼容测试；数值测试需用 `.gpu-lab\venv\Scripts\python.exe -m unittest tests.test_musetalk_vae -v`，验证完整有限 FP16 值域、FP32 舍入边界、随机批次、通道顺序与只回传 uint8，不能把主环境跳过当通过。
- 常驻/并行模式：帧顺序和异常传播、生产者中断后的消费线程关闭、同一进程两次请求与退出、默认常驻及独立进程切换；实际 GPU 验证另检查两页模型/参考加载次数、音轨、帧数和进程结束。
- 驱动：用受控假的模型模块或 HTTP 服务检查命令/API 契约。此类测试不验证生成口型。
- 资料提取：多编码 TXT/MD、PDF 分页、DOCX 段落/表格、PPTX 正文/Notes、扫描页/OCR 错误及来源定位。旧 DOC/WORD 与本地 OCR 另有真实 Windows 验证。
- 大模型创作：独立项目配置、各提供商请求契约、长文档逐段摘要、JSON 修复边界、来源和版式容量校验；测试不调用付费模型。旧 LandPPT 环境/数据库读取仅作为明确兼容入口单独测试。
- 模板与工作流：原生版式/母版保留、详细 Notes、PPT Master 质量门槛、逐页失败续跑、配置变更缓存失效、原文件保护、stage 顺序和密钥不落盘。
- 资料 GUI：实际 Tk 控件、第三页签、文件增删、两页签共享模型配置/本次覆盖、秘密字段不进入命令行、真实 CLI 解析契约。
- 页数模式：自动规划可返回不同页数、固定页数严格校验、CLI `--slides auto`、GUI 禁用数字框并在切回时保留数值；检查模式切换的缓存失效和导入大纲优先级。
- 讲稿长度：CLI/GUI `auto` 与固定数字兼容；使用本项目活动模型，按已生成页面内容及前后文生成讲稿；覆盖短结束语、纯文本/控制标记校验、上下文缓存与失败续跑。
- Windows 桌面嵌套进程：真实 `pythonw → python → avatar → worker`，worker 实际写入 stderr 并返回 JSON，确认输出实时进入 GUI 与日志；另测错误尾部、密钥脱敏、缺解释器错误和回调异常清理进程。
- 本轮六项改进：旧章节数字标题回归；原生图示/来源图片与 Notes；Word OLE 优先和 POTX 图片；标题命名、并发名字预留、同任务复用和未知输出保护；真实 Tk 模型窗口/数字人控件；CLI 结果与成功通知。
- 模型当页布局修复：结构合法但真实模板不够高或连接标签碰撞时，在 Notes 阶段前返回错误给模型；覆盖长说明、双向连接、分支流程和辅助正文内边距，禁止静默截断内容。
- Agnes 结构化输出：重复真实来源先去重，未知/空来源仍拒绝；嵌套引用错误列出准确字段和可用 id；真实本地 HTTP 验证失败输出与累计问题参与修复。共享 GUI/CLI 的严格 JSON 开关均传入配置，外部 Agnes 真实任务另作联测。
- RGB/调色板/RGBA 图片混合：视频起点、帧数、逐页颜色和字幕时钟均有断言，防止容器时长正确但前段画面丢失。

## 独立模型、已有 PPT 与人工讲稿回归

本轮相关用例可单独运行；真实服务联测另列，不与模拟响应混用：

```powershell
.venv\Scripts\python.exe -m unittest tests.test_model_settings tests.test_ppt_notes tests.test_notes_editor tests.test_model_integration tests.test_tts_voices -v
```

| 测试模块 | 验证内容 |
|---|---|
| `test_model_settings` | 项目独立配置、真实 Windows DPAPI 往返、密钥不明文落盘、空密码保留/显式清除、环境变量优先级、损坏配置及原文件保护；Chat/Responses 的真实本机 HTTP JSON 请求 |
| `test_ppt_notes` | 模型请求包含实际页文字、表格/图数据与前后文；只改 Notes，原生部件字节保持；控制标记、注释和空步骤保留；`missing` 仅处理缺失讲稿；失败缓存续跑、不替换未知已有输出 |
| `test_notes_editor` | 实际 Tk 逐页切换保留未保存文字，保存/另存与失败处理；继续视频使用已保存文件 |
| `test_model_integration` | 两个 CLI 的共享模型参数、资料入口默认独立、CLI/API `keep` 兼容；配置文件相对路径与输出覆盖保护 |
| `test_tts_voices` | 后端独立默认值和音色列表、中文男女声/方言/英语选项、显示名与 ID 转换、自定义 ID、Edge 刷新失败保留现有选项 |

GUI 回归另覆盖“PPT 转视频”默认 `enhance`、两个模型按钮共用同一设置、异步保存/连接测试、按后端切换音色，以及编辑后继续设置 `keep`、清空旧 output/build。`keep` 路径不会调用创作模型；生成/完善 Notes 则必须通过配置模型或命中已验证缓存。

## 独立配置与两种真实音色联测

本轮真实结果保存在 [project_model_live/verification.json](../.verification/project_model_live/verification.json)，由本项目配置完成模型与配音请求：

- 资料创作流程实际调用模型 **7 次**，已有 PPT 讲稿增强实际调用 **3 次**，使用 `deepseek-v4-flash`。
- 人工修改 Notes 后继续出片，模型调用为 **0 次**，人工讲稿保留；源 PPT 未改动，29 个原生部件保持不变。
- 晓晓 `zh-CN-XiaoxiaoNeural` 与云希 `zh-CN-YunxiNeural` 均使用真实 Edge TTS，生成有音轨的视频。

| 真实产物 | 时长 | 帧数 |
|---|---:|---:|
| [模型讲稿 · 晓晓配音](../.verification/project_model_live/模型讲稿_晓晓配音.mp4) | 41.64 秒 | 1041 |
| [人工讲稿 · 云希配音](../.verification/project_model_live/人工讲稿_云希配音.mp4) | 52.52 秒 | 1313 |

两份视频的起始时间均为 0。这些结果验证真实模型调用、Notes 保存/人工续跑和所列音色；不能据此宣称其他模型服务或全部音色均已实测。完整本轮验收见 [VERIFICATION.md](VERIFICATION.md)。

## 资料生成的本机全流程

```powershell
.venv\Scripts\python.exe materials2video.py examples\materials_demo.md --output outputs\materials_flow\reset_course.pptx --stage avatar --slides 3 --notes-words 200 --topic "SoC 复位设计与验证" --audience "数字芯片验证初学者" --requirements "完整解释资料中的设计约束与验证步骤；每页Notes不少于200字；不要补充资料中没有的指标" --render powerpoint --tts-workers 2 --avatar-ref "F:\BaiduSyncdisk\自媒体素材\我的照片.jpg"
```

按当前版本运行该命令时，使用本项目已保存的模型配置、指定模板、真实 Edge TTS 和本机 MuseTalk，需要网络、PowerPoint 与 GPU 环境。它与离线单元测试分开运行。此前结果位于 `outputs/materials_flow/`，自动复核脚本为 `.verification/verify_materials_flow.py`：对原片/小窗成片完整解码、比较音轨 SHA256、检查视频流从零开始、每页中点画面、帧数和母版 XML。真实结果见 `VERIFICATION.md`。

## 本机实际出片

```powershell
.venv\Scripts\python.exe tests\make_sample_pptx.py
.venv\Scripts\python.exe ppt2video.py examples\sample.pptx --render powerpoint --subtitles --tts-workers 2 --build .verification\real_build --output examples\sample_verified.mp4
```

10 页输入覆盖隐藏/skip（输出 8 页）、三种分步、空白页、术语、停顿及数字人页标记。检查页面文字、配音内容、字幕同步及步骤切换。`.verification/` 是本机运行缓存，不应提交。

## 发布前人工验收

1. 校对 `notes_review.md`，确认没有把控制标记或内部备注读出来。
2. 检查 PPT 字体、图表、分步顺序；完整听一遍专业术语和多音字。
3. 检查字幕是否挡住内容，横竖屏留白是否合适，背景音乐是否过响。
4. 有片头时确认第一条正文字幕与数字人同时偏移。
5. 数字人检查口型、脸部边缘、绿幕残留和页间换位；静态小窗不等于口型模型验收。
6. 确认最终视频可播放、有音轨、章节与 SRT 对应。
7. 需要人工改稿时，先保存或另存 Notes，再通过“保存并继续生成视频”出片；检查讲稿处理为 `keep`、输入为刚保存的文件、旧 output/build 已清空。
8. 确认当前 TTS 后端与音色 ID 对应；刷新 Edge 音色失败时，现有选择应保留，界面仍可操作。

GPU 安装/推理日志由 `gpu_verify/` 单独记录；因网络、权重或模型环境失败时保留真实错误，不以模拟测试替代。
