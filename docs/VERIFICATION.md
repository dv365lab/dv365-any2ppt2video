# 本机验证记录

日期：2026-10-07。环境：Windows、Python 3.12、FFmpeg 9.0、PowerPoint、RTX 5090 32GB。原始 `artifacts/` 保持不变。

## 标准 / 1.1 倍播放语速（2026-10-08）

两个生成页新增“播放语速”，默认标准 1.0 倍，可选快速 1.1 倍；资料页编辑备注后继续生成视频保留选择。统一在 TTS 音频转 WAV 时用 `atempo` 变速，保留音高，逐词字幕时间同步缩放；页面与数字人继续使用变速后的逐页 WAV 和时间轴。原始 TTS 缓存可复用，显式停顿和最低页时长保持原有含义。

本轮相关 **123 项测试全部通过**（其中新增 15 项），耗时 13.449 秒。命令：`.venv\Scripts\python.exe -m unittest tests.test_pipeline_core tests.test_pipeline_features tests.test_pipeline_e2e tests.test_pipeline_mixed_images tests.test_convert_avatar_pipeline tests.test_materials_gui tests.test_encoding_gui tests.test_tts_voices tests.test_convert_avatar_gui tests.test_speech_speed tests.test_speech_speed_gui -q`；日志 `.verification/speech_speed_tests.log`。

新增测试覆盖真实 Tk 下拉选项、默认值、参数传递、备注编辑后继续生成、非法倍速，以及真实 FFmpeg 音频和视频。2.2 秒测试音频在快速模式下约为 2 秒；440 Hz 测试音的频率保持不变。同一 build 依次标准→快速→标准，字幕、分步与音视频时长一致，后两轮均复用 TTS 缓存，最终标准 WAV 哈希恢复。此次使用离线测试音和测试页面渲染，没有调用云端 TTS 或重新运行 GPU 口型推理。

## 自动验证

完整命令：`.venv\Scripts\python.exe -m unittest discover -s tests -t . -v`。全局配音规则更新后的最新运行 **417 项：412 通过，5 项因主环境无 PyTorch 跳过**，耗时 26.329 秒，日志 `.verification/pronunciation_release_tests.log`。本次读法相关 16 项均实际运行通过。5 项图像 CUDA 用例在此前 GPU 环境的 `tests.test_musetalk_vae` 组中 **8 项全部通过**，本次未修改其实现；日志 `.verification/cuda_vae_release_tests.log`。此前 GPU 优化的 401 项日志为 `.verification/gpu_acceleration_final_tests.log`，一键数字人的 372 项日志为 `.verification/convert_avatar_final_tests.log`。

## 全局读法与每段动态读取（ppt2video 0.8.0）

- 新增 `config/pronunciation.json`，两个生成页的“配音读法规则…”按钮指向同一文件。固定术语、正则文字替换及逐字符规则按 JSON 格式追加；每个口播段生成前重新加载，不依赖大模型记忆或提示词。
- 真实 Edge 云希配音输入为 `IOMMU通过AXI读取0x1000，数据为0x00AF。`。逐词时间戳确认 `I/O/M/M/U`、`A/X/I`、两次“十六进制”及 `一/零/零/零`、`零/零/A/F`；音频总时间轴 11.28 秒。源 PPT 哈希不变，SRT 仍包含原来的 IOMMU、AXI、0x1000、0x00AF，校对表显示读法预览。
- 第二次运行实际命中语音缓存。离线真实 FFmpeg 用例在第一次合成回调中修改规则，第二页实际使用新规则；再次运行不产生新 TTS 调用，再修改实际读法只新增对应缓存，证明每段读取和缓存选择均已接通。
- 回归覆盖合法/非法十六进制、前导零、A–F、大小写覆盖、长数据字幕保护、无链式改写、捕获组和二进制逐位扩展、SSML 音素/转义、按展开文本对齐与估时，以及规则文件不被任务结果覆盖。

真实配音证据为 `.verification/pronunciation_live/first_verification.json`（一次真实请求）及 `verification.json`（缓存复跑与时间戳核验），日志 `.verification/pronunciation_live.log` 和 `pronunciation_live_cache.log`；复核脚本 `.verification/pronunciation_live.py`。音频为该目录的 `build/audio/slide_001.wav`。只替换 PPT 渲染为测试图片，TTS、音频转换与成片编码均实际执行。本轮没有重新运行未修改的 GPU 数字人算法。

## GPU 编码与 CUDA 后处理（ppt2video 0.7.0 / avatar_pip 0.5.0）

对正在运行的用户任务进行只读采样，确认常驻 worker 和 NVENC 均已工作；GPU 多点采样在 16–100% 之间，worker 约占整机 CPU 的 7.7–8.6%。本次补齐原来仍在 CPU 编码的主视频与中间片段，并迁移 VAE 图像后处理，没有中断用户任务。

- 使用 GUI 构造的实际命令执行 PowerPoint、Edge TTS、MuseTalk 和全部编码阶段，得到 **1920×1080、25fps、5.32 秒、133 帧**的完整数字人成片。日志确认主视频使用 NVENC p1，两个规范化片段使用 NVENC p2，最终合成使用 NVENC p4。
- 主视频与成片完整解码、起点/时长/帧数检查通过，AAC 音轨 SHA256 相同；422×422 左上圆角小窗及第二页 `[avatar=off]` 的像素检查通过，抽帧已查看。原 PPT 与用户照片哈希保持不变。证据为 `.verification/gpu_acceleration_live/verification.json`，日志 `.verification/gpu_acceleration_live.log`，复核脚本 `.verification/gpu_acceleration_live.py`。
- 静态 PPT 交错 A/B：旧全核 CPU 与 GPU p1 耗时接近（2.127 / 2.176 秒），GPU 的 CPU 核秒减少约 94.2%，抽帧 SSIM 最低 0.999255。不能据此宣称整片加速。片段归一化短样本 GPU 耗时略长，但 CPU 核秒减少约 61.8%。两轮数据及先前不利结果见 `PERFORMANCE.md`。
- VAE 后处理在 batch32 FP16 小张量微基准中约快 10.82 倍，主机回传字节减半；所有有限 FP16 值、FP32 舍入边界和随机批次均逐像素一致。该倍数只代表后处理，不代表完整视频。
- 自动测试覆盖 NVENC 可用性探测缓存、运行失败时单次 CPU 回退、强制模式报错、小尺寸/无损兼容、片段回退后重新统一编码、三个 GUI 页签及资料流水线参数传递。未采用全幅 CUDA 合成试验路径，生产版保持已验收的尺寸与合成行为。

## PPT 转视频一键添加对口型数字人（ppt2video 0.6.0）

通过桌面 `make_command("convert", ...)` 构造实际 CLI，执行 PowerPoint 渲染、真实云希 Edge 配音和 RTX 5090 MuseTalk 推理；输入为两页验收 PPT 与用户已指定的参考照片。第一页面显示小窗，第二页使用 `[avatar=off]`。

- 主视频与数字人成片均为 **1280×720、25fps、5.32 秒、133 帧**，视频流从零开始，完整解码通过；合成前后 AAC 音轨 SHA256 完全相同。
- GUI 的左上角、圆角矩形、0.18 宽度实际传入推理与叠加，得到 230×230 小窗。第一页指定区域产生显著像素变化；第二页关闭小窗后与主视频对应区域一致（仅微小重编码差异）。实际抽帧已查看。
- 首次端到端验收脚本耗时 24.104 秒；再次运行耗时 2.739 秒，两者均包含产物检查。两页配音和数字人片段命中缓存，复跑没有重新初始化 GPU 模型。原 PPT 与参考照片哈希前后不变。
- 成功的 `build/result.json` 包含实际 PPT、主视频、数字人成片与日志路径，GUI 按 avatar 阶段核验三个产物。自动测试另覆盖增强 Notes 副本进入渲染/TTS、dry-run 不需要人物素材、输入冲突在模型/TTS 前失败、数字人失败保留视频/WAV/旧成片与日志、缓存续跑。
- 真实 Tk 检查新阶段及人物控件显隐；复现并修复在 Notes 编辑器打开后切换主窗口页签导致 avatar 选项丢失的问题。继续操作保留来源页签选择与人工 Notes。

复核脚本 `.verification/convert_avatar_live.py`；首次/缓存报告为 `.verification/convert_avatar_live/verification_first_run.json` 与 `verification.json`，日志为 `.verification/convert_avatar_live.log`、`convert_avatar_cache.log`。成片为 `.verification/convert_avatar_live/讲义 配音_avatar.mp4`。本轮真实验证选用 `notes_mode=keep`，没有重复调用未修改的创作模型。

## Agnes 结构化输出与真实失败任务恢复（0.4.1 / ppt2video 0.5.1）

用户失败任务位于 `outputs/.authoring/jobs/PCIe_001_WeChat-4f577c6d44a1/`，原错误为第 6 页 `source_refs 必须是包含 1–1 条文本的数组`。`job.json` 确认大纲、正文和讲稿均配置为 `agnes-2.5-flash`，前 5 页已有模型生成缓存；真实重新请求第 6 页成功。原失败响应没有保存，不能断言那一次引用数组的具体形态；重复真实 id 的回归可准确复现同一错误，现已改为先核验再去重，并为修复请求提供准确字段位置和允许的 id。

恢复过程中保存的真实响应还暴露出未转义引号、图示结构与文字容量错误。修复会回传失败输出及累计问题，当前 Agnes 配置已启用经真实接口验证的 JSON 输出模式；大纲提示绑定图示容量，逐页提示明确顶层 columns、visual 类型和合并后的当前版式文字上限。空引用、虚构来源和超出模板容量的内容仍被拒绝，没有用删除内容或模拟模型响应绕过校验。

- 原 24 页大纲与通过校验的正文缓存得到复用。最后一次续跑实际完成 **27 次 Agnes 请求**，包括结尾页修复与全部 24 页详细 Notes；讲稿为 **72–943 字符**，没有统一填充至固定长度。单次模型响应曾耗时 168 秒，基础连接测试通过不意味着完整任务没有模型延迟或内容校验错误。
- 完成的 PPT 为 `outputs/CPU把任务交给加速卡之后，PCIe到底在忙什么？ (2).pptx`：**24 页、17 页图示**，全部 Notes 已写入，文档标题与生成标题相同。24 页实际 PowerPoint 渲染成功，全部概览及第 3/16 页原尺寸图已查看。原始资料与模板哈希保持不变，19 个母版/版式/主题部件字节相同。
- Office schema、关系、部件及模板基线验证输出 `All validations PASSED!`，退出码 0；首次验证工具缺少 `defusedxml` 后，仅在本机验证环境补齐并重跑。
- 真实 Tk 验证两个页签共享“严格 JSON 输出”，当前读出“开启”；内容请求高度 622px，配置窗口高度 700px。两个 CLI 的 `--json-mode/--no-json-mode` 有解析和配置传递回归。连接测试提示已明确其为基础 JSON 生成检查，完整 PPT 仍逐页校验。

证据：`.verification/agnes_ppt_qa.json`、`agnes_resume/report.json`、`agnes_json_gui_qa.json`、`agnes_office_validation.log`、`agnes_resume.log`；复核脚本为 `.verification/verify_agnes_ppt.py`。渲染图保存在 `.verification/agnes_resume_preview/`，Notes 校对表为该资料工作目录的 `notes_review.md`。本次按用户的 PPT 阶段完成，没有重复执行配音或 GPU 数字人阶段。

## 独立模型、Notes 编辑和多音色（materials2video 0.4.0 / ppt2video 0.5.0）

- **本项目配置**：此前授权使用的模型设置已一次性迁入 `.settings/model.json`，Windows DPAPI 加密保存密钥。当前运行默认只读取本项目设置；两个页签共享配置。真实 JSON 生成连接测试通过，使用 OpenAI 兼容接口的 `deepseek-v4-flash`，证据为 `.verification/own_model_connection.json`。设置测试另覆盖 Chat/Responses 请求、显式环境变量、覆盖优先级和失败时保留配置。
- **资料生成实际调用模型**：合成复位资料生成 3 页大纲、逐页正文与 Notes，共 7 次真实模型调用。验收脚本令参考项目配置读取与外部导出入口一旦被调用就报错，独立流程仍成功。输出为 `.verification/project_model_live/materials/复位检查入门.pptx`。
- **已有 PPT 讲稿实际调用模型**：3 页测试 PPT 中，选中的 2 页经 3 次真实调用完成讲稿；隐藏页保持原稿，`[next]`、停顿、数字人标记及不朗读注释保留，源文件哈希不变。增强后的 Notes 写入 `ppt_build/existing_notes.pptx` 副本，PowerPoint 渲染及晓晓真实配音生成 **41.64 秒、1,041 帧**视频。
- **人工修改后继续**：将生成 PPT 的第 2 页改为人工讲稿，另存后从 GUI 构造继续命令，自动使用 `keep`；在模型入口被设置为一旦调用就报错、配置文件不存在的条件下，云希真实配音仍完成 **52.52 秒、1,313 帧**视频。人工讲稿保留，校对表包含修改文本，模型调用为 0，源 PPT 及 29 个原生页面/媒体/版式等部件保持不变。两份视频完整解码、起始时间、帧数与时长检查均通过。
- **实际 Tk 与音色目录**：两个模型按钮共享设置变量，界面不再展示参考项目名；PPT 转视频默认生成/完善讲稿。逐页编辑器检查切页保留、保存/另存与继续时清除旧高级参数，避免重新增强覆盖人工稿。资料页音色控件位于主表单首屏。在线读取 322 个 Edge 音色，17 个常用预设 ID 均有效；其中晓晓和云希实际配音验证如上，未将目录校验描述为全部音色已出片。

真实联测证据为 `.verification/project_model_live/verification.json`，脚本为 `.verification/run_project_model_live.py` 与 `.verification/verify_model_editor_live.py`；日志为 `project_materials_live.log`、`project_ppt_live.log` 和 `model_editor_live.log`。GUI/在线目录证据为 `.verification/gui_independent_settings_qa.json`。本轮未重复运行没有变动的 GPU 口型推理。

## 章节标题、图文生成、GUI 与输出保护（0.3.0 / ppt2video 0.4.2）

- **原标题错误已复现**：旧 `article_generated.pptx` 的 3/8/13/22 页标题读为 03/08/13/22。修正版保留原 28 页和 Notes，章节页改为小号章节标识与大号真实标题，标题读取、实际 PowerPoint 渲染均确认修复；原 PPT 未改动。产物为 `outputs/芯片为什么需要AXI：从CPU读一个数据说起（标题修正版）.pptx`，报告 `.verification/axi_title_repair.json`。
- **真实模型图文生成**：读取用户 `AMBA-AXI/001/article.md`，沿用当前 LandPPT 配置生成 23 页；其中 17 页有原生图示（架构 1、流程 5、交互顺序 3、对比 8），该资料没有来源位图，未编造照片。逐页 Notes 完整生成，模板的 19 个母版/版式/主题部件保持不变。PPT 文档属性和文件名使用完整大纲标题，生成结果保存于 `outputs/AXI 验证实战：从 CPU 读 0x1000 开始.pptx`。
- **真实排版修复**：第一轮发现两条辅助正文放不下，以及长节点说明/图注、密集双向边、分支流程连线拥挤。均用实际页面补回归修复，不截断原文或 Notes。全部 23 页已经 PowerPoint 渲染和预览检查，密集的 5/10/22 页另看原尺寸。`.verification/axi_visual_qa.json` 记录页数、标题、Notes 与模板一致性；`.verification/axi_visual_final_preview/` 保存全部页面图。
- **生成前布局校验**：每页模型输出现在调用纯内存 `validate_page_layout()`，容量和连接标签碰撞问题进入当页 JSON 修复；无需等整份 Notes 完成才发现问题。已验证第一次布局失败会把错误完整传回模型、第二次修复成功。真实短片的另一组较长地址标签暴露碰撞后已补通用检测，缓存只重生成受影响第 1 页内容；原 23 页仍全部通过该检查。
- **命名与覆盖**：默认使用大纲标题；文件组中任意既有 PPT/视频/字幕/build 都参与重名判断，不同任务原子预留不同名字；未知既有 PPT 自动编号，自定义视频路径不属于当前任务则提前拒绝。实际 CLI 返回真实命名路径，成功 JSON 不覆盖原资料/产物。并发预留、同任务复用、标题清理与别名保护均有测试。
- **GUI 与模型**：真实 Tk 验证资料页头像位置/大小/形状、固定模型按钮与独立配置窗口、继承/显式覆盖、成功结果窗口和文件按钮；取消/失败不提示成功。结果通过每次唯一 `--result` 文件读取，避免打开旧产物。
- **短视频端到端**：使用 GUI 构造的真实命令，实际模型、PowerPoint、Edge TTS 和 MuseTalk 跑完 3 页图文验收短片。最终修正版为 77.76 秒、1,944 帧。PPT、配音视频、数字人视频共用标题文件名；右上角、圆角矩形、宽度 12% 实际为 230×230，位置像素差异与遮罩检查通过。完整解码与 AAC 音轨一致性通过，GUI 成功结果读取到全部产物。证据为 `.verification/gui_visual_smoke_qa.json`、`gui_visual_smoke_final.log`；该短片是独立验收，不冒充 23 页完整长片。原有底部烧录字幕在部分画面会覆盖辅助说明，此次未改变字幕布局。

来源图片另有 Markdown 本地引用、Word/PPT/PDF 嵌入位图回归；旧 DOC 的 OLE 签名优先及 POTX 图片读取不改源文件均通过。PPT Master 官方 checker/native exporter/postflight 对普通及最密集图示均实测通过、0 警告，记录在 `.verification/axi_dense_master.pptx` 及 `outputs/axi_visual_review/`。

## Windows 桌面数字人启动修复（materials2video 0.2.1）

用户的 `article001_generated.mp4` 已完整生成，32 页、2621.04 秒、65,526 帧，各页 WAV 与时间轴一致。失败发生在数字人子进程第一次打印 `[GPU] 初始化常驻模型`，尚未加载模型。真实用户视频和照片在三层 `pythonw` 启动方式下，1.7 秒内复现 `drivers/musetalk_worker.py:149` 的 `OSError: [Errno 22] Invalid argument`：嵌套子进程继承了无效的标准错误句柄；数字人父进程的 stdout/stderr 又均为 None，所以 GUI 只看到退出码 1。

证据：`.verification/pythonw_stdio_probe/actual_avatar_exception.json`。GUI 任务现使用同一虚拟环境的 `python.exe`，继续隐藏窗口；资料工作流显式建立输出管道，实时转发且保存 `avatar.log`，失败展示实际错误尾部并在结果中记录日志路径。无需改动口型模型或 GPU 驱动。

回归使用真实轻量的 `pythonw → Python → 数字人 → worker` 多层进程，worker 实际写 stderr 后返回 JSON，验证 GUI 与日志均收到输出。并检查实时转发（子进程等待父进程确认输出后才能结束）、错误脱敏、输出尾部、子树取消、失败保留已完成主视频。仅检查 stderr 是否为 None 无法检出本问题，测试必须实际写入。

已直接复用用户主视频和全部 WAV，从数字人阶段续跑 32 页完成：`outputs/article001_generated_avatar.mp4`，1920×1080、25fps、2621.04 秒、65,526 帧，约 22 分钟完成口型与最终 NVENC 叠加。完整解码通过，AAC 音轨 SHA256 与原视频一致；原 PPT、原视频、参考照片哈希与恢复前一致。首／中／末页已抽帧查看，小窗和页面正常；第 17 页较长字幕与右下小窗存在部分重叠，这是单独的布局问题，本次启动修复未改动其位置。

恢复记录：`.verification/article001_recovery_qa.json`，复核脚本 `verify_article001_recovery.py`，完整恢复日志 `outputs/article001_generated_authoring/avatar.log`；原失败结果保存在 `.verification/article001_before_recovery.json`。

## 按内容决定页数（materials2video 0.2.0）

先以新用例复现旧版拒绝自动页数，再实现 `--slides auto` / `slide_count=None`。新增 13 项测试覆盖 CLI、实际 Tk 模式切换、模型提示词与页数边界、逐页生成、实际页数返回、模式切换缓存失效、导入人工大纲优先级。默认指定 10 页与固定 1–100 页的严格校验保持兼容。

真实模型以 `examples/materials_demo.md` 为资料，自行规划 **12 页**并完成 PPT 与 Notes。`job.parameters.slide_count=null`，PPT、大纲、逐页 JSON 与 PowerPoint 渲染图均为 12 页，全部页面已查看，未发现文字溢出或缺页。产物为 `outputs/auto_pages/reset_auto.pptx`，报告 `.verification/auto_pages_qa.json`，日志 `.verification/auto_pages_live.log`。本轮讲稿目标固定 180 字，单独验证自动页数。

## 讲稿按每页内容自适应（materials2video 0.2.0）

先复现旧版拒绝 `notes_words=None`，再参考本地 LandPPT 的实际页正文、受众、相邻页和上一页讲稿上下文流程实现。新增 16 项测试覆盖两种模式独立切换、实际页面输入、简短结束语、独立 `speech_script` 模型角色、纯文本与来源校验、上下文缓存失效、失败续跑及已有完整 PPT 保留。

真实模型测试导入此前校验的 3 页大纲，以 `--slides auto --notes-words auto --stage ppt` 运行：先生成并验证 3 页实际内容，再调用继承的 `speech_script` 角色模型生成讲稿。封面、内容页、总结页分别为 **172、514、294 个字符**，全部写入 PPT Notes，PowerPoint 打开及 3 页渲染通过，页面已逐张查看。再次运行复用 3 页展示内容、全部讲稿及 PPT，未再次生成。既有 `ppt2video --dry-run` 正确读出 3 页口播，后续出片接口兼容。

产物为 `outputs/adaptive_notes/reset_adaptive.pptx` 和对应 `reset_adaptive_authoring/notes_review.md`；报告 `.verification/adaptive_notes_qa.json`，复核脚本 `.verification/check_adaptive_notes.py`；日志 `.verification/adaptive_notes_live.log`、`adaptive_notes_cache.log`、`adaptive_notes_handoff.log`。本轮针对生成/PPT/Notes/缓存/出片入口验收，未重复运行无变化的 TTS 与 GPU 合成。

## 资料 → 模板 PPT / Notes → 配音视频 → 对口型数字人

实际输入为 `examples/materials_demo.md` 的合成 SoC 复位技术资料，模板为用户指定的 `F:\BaiduSyncdisk\自媒体素材\PPT模板\PPT-Template-XHS-CN-v5.pptx`。本次只读沿用 `F:\Projects\LandPPT` 配置：OpenAI 兼容接口、`deepseek-v4-flash`、Chat Completions。密钥未写入报告、任务产物或命令行。

- 模型实际生成 3 页大纲、逐页内容和 Notes，三页口播分别为 491、503、398 字符；另附不朗读的来源注释。PowerPoint 实际打开及渲染成功，三页图均已查看，无正文溢出。输出保留原模板的 10 个母版、版式及主题 XML，字节比较相同。
- Edge TTS 实际配音，生成字幕、章节和逐页 WAV；MuseTalk 使用用户参考照片，在 RTX 5090 上逐页推理。三页复用同一模型和参考，单页推理为 57.5、48.0、39.0 秒，GPU 阶段批量为 32，生成/叠加使用兼容的 FFmpeg 8.0.1 NVENC。
- PPT 原视频及数字人成片均为 **1920×1080、25fps、283.16 秒、7,079 帧**，视频流从 0 开始且与音轨等长；两份视频完整解码通过。添加数字人前后 AAC 音轨 SHA256 完全相同。
- 原视频三页中点抽帧与原页面图比较，排除字幕区域后的最大 MSE 为 0.7331；数字人第二页抽帧已查看。上述为自动校验与画面抽检，不代表逐秒人工听审。
- 第二阶段复跑日志确认大纲、三页内容、PPT 与配音均命中缓存，再继续数字人阶段。Azure 显式地址/模型覆盖和服务异常密钥脱敏另经失败用例复现后修复，CLI 实际输出有回归检查。

产物：`outputs/materials_flow/reset_course.pptx`、`reset_course.mp4`、`reset_course_avatar.mp4`；大纲、页面和 Notes 位于 `reset_course_authoring/`。报告为 `.verification/materials_final_qa.json`，复核脚本 `.verification/verify_materials_flow.py`，完整日志 `.verification/materials_flow.log` 和 `materials_flow_avatar.log`。个人参考素材生成的视频放在已忽略的本机 `outputs/`。

联测曾暴露 PowerPoint 输出 PNG 的 RGB/调色板模式不一致，导致 FFmpeg 视频轨丢失前段画面，但音频和容器总时长正常。现在编码前统一工作副本的 RGB 与画布，编码后检查视频流起点、时长及帧数；混合 RGB/P/RGBA 图片的 3 项回归和修复后真实成片均通过。

资料提取另验证了真实 `.doc/.word` 的 Word COM 转换，以及纯扫描中英文 PDF 的本地 OCR。OCR 证据为 `.verification/source_ocr/extracted.json`，英文正常提取，中文仍有“空闲→空采”等识别错误，产物明确提示逐页校对。Word/PPT 内嵌图片不执行 OCR，可另存 PDF 后读取。详细使用见 [AUTHORING.md](AUTHORING.md)。

## 模型常驻与流水并行（avatar_pip 0.4.0）

实际 GPU 短片：两次 3 秒生成复用同一个进程，首次 19.366 秒，后续 2.782 秒；模型与参考各准备一次，关闭后进程退出。实际长片：两页 104.56 秒，出片 94.796 秒，2,614 帧完整解码，原音轨 SHA256 一致。新模式默认启用，任务结束释放模型；详见 [PERFORMANCE.md](PERFORMANCE.md)。

## 性能修复（avatar_pip 0.3.2）

已验证遮罩缓存、数组融合与原算法逐像素一致，帧管道不生成 PNG，NVENC 编码可用。用户第 1 页相同的 52.28 秒配音与照片实测出片耗时 53.401 秒；此前截图中为 203 秒，约快 3.8 倍。成片完整解码、音轨哈希一致检查通过。详见 [PERFORMANCE.md](PERFORMANCE.md)。

## 照片编码错误修复（avatar_pip 0.3.1）

用户参考照片为 1279×1706，宽度是奇数。用上游原始 x264/yuv420p 参数可复现失败及后续 `moov atom not found`；上游图片分支还会在清理时访问未定义的 `save_dir_full`。

接线脚本改为在临时目录将照片保存为单帧 FFV1 视频，向右/下各最多补 1 像素为偶数尺寸，走已验证的视频分支。回归测试确认原像素保持、原文件不变，并拒绝损坏的 MP4 或 temp 中间文件。

已使用用户原照片完成 RTX 5090 实测：`outputs/photo_lipsync_fixed.mp4`，1920×1080、75 帧、3.000 秒，生成与合成约 26 秒。FFmpeg 完整解码通过，输出音轨 SHA256 与原片一致，源照片 SHA256 前后相同。日志为 `.verification/photo_lipsync_fix.log`；个人素材生成的验证视频放在已忽略的 `outputs/`，没有放入公共示例。

## 内置对口型模式（avatar_pip 0.3.0）

桌面界面默认“对口型（MuseTalk）”，直接命令为 `--driver musetalk`，无需 `--driver-cmd`。

本机 RTX 5090 使用最终代码和 `--force` 实际生成 `examples/lipsync_musetalk.mp4`：1920×1080、25fps、75 帧、3.000 秒，耗时约 36 秒。输入来自 PPT 成片前 3 秒，模型使用对应的逐页 WAV。成片原音轨 SHA256 与输入完全相同；由 GUI 构造的同一命令再次运行命中片段缓存，耗时 0.688 秒。

证据：`.verification/musetalk_mode.log`、`musetalk_cache.log`、`lipsync_mode_qa.json`。复核脚本为 `.verification/check_lipsync_mode.py`。Tk 实际初始化已检查默认驱动与各模式参数显隐。

实跑中发现桌面进程未继承安装时的模型缓存变量，已修复为只向推理子进程注入现有 `.gpu-lab/torch-cache` 与 `hf-cache`。单测使用真实轻量子进程验证，不改变父进程环境。这里验证配音同步的文件生成，不提供麦克风直播。

## 实际视频

| 验证 | 结果 | 证据 |
|---|---|---|
| PowerPoint 真实渲染 | 通过 | 10 页原稿，额外两轮分步渲染 |
| edge 中文真实配音 | 通过 | 并发 2，逐词时间戳，缓存复跑命中 |
| 横屏完整成片 | 通过 | `examples/sample_verified.mp4`，1920×1080/25fps/48.36s，有音轨、字幕与章节 |
| 竖屏成片 | 通过 | `examples/vertical_verified.mp4`，1080×1920/25fps/14.36s，等比页面与中部字幕 |
| 每个分步画面 | 通过 | 两片共 16 个步骤中点，逐帧与原页面图比较，横屏最大 MSE 0.41971，竖屏 0.57317 |
| 静态/待机数字人叠加 | 通过 | `examples/avatar_static_verified.mp4`，48.36s；关闭页和换位有独立像素回归 |
| 中文 PPT + 实际 GPU 数字人 | 通过 | `examples/chinese_gpu_avatar_verified.mp4`，1920×1080/25fps/3.000s；同一页 WAV 驱动 MuseTalk，强制重生成与合成耗时 36.61s |
| 片头片尾/BGM/章节 | 通过 | 离线测试音 + 真实 FFmpeg，字幕/步骤偏移、无声补音、章节嵌入、封面抽取均有断言 |
| Tk 桌面界面 | 通过 | 控件初始化及真实子进程树取消检查；`.verification/gui_cancel_smoke.json` |
| JSON/API 接口 | 通过 | 任务清单实际 dry-run，路径/类型/错误处理有测试 |

画面比较报告位于 `.verification/actual_video_checks.json`，记录视频 SHA256、每帧采样时间、原图、ROI 和像素误差。复跑：`.venv\Scripts\python.exe -m tests.test_pipeline_actual_video`。已查看横屏全部页面概览及横屏/竖屏/小窗实际抽帧；未把自动画面检查描述成完整人工听审。

## 外部后端与 GPU

- RTX 5090 + PyTorch 2.7.1/cu128：真实 CUDA 张量运算已通过。
- MuseTalk：**真实口型推理与画中画端到端均通过**。单次模型推理 49.3 秒，生成 704×1216、75 帧、3.000 秒 H.264/AAC；`avatar_pip --driver cmd` 再次调用模型并合成耗时 41.4 秒，生成 1280×720、75 帧、3.000 秒成片。原视频与成片已分别 ffprobe 检查和抽帧查看，证据在 `../gpu_verify/reports/latest_musetalk.md` 和 `.log`。初次旧 ResNet18 权重加载失败及修复后成功均保留在记录中。
- Azure / OpenAI 兼容 **TTS**：接口与请求契约可测试，尚未实际调用对应配音服务。资料生成所用 OpenAI 兼容 **大模型** 已真实验证，见上方资料创作记录；Anthropic、Google、Ollama 和 Azure 模型适配器仍以请求契约测试为依据。
- LatentSync / Duix：适配器、路径和调用流程有测试；未加载真实模型或真实 Duix 服务。
- LibreOffice：本机验收使用 PowerPoint；没有运行 LibreOffice 渲染验证。
- PPT Master：官方最终检查 1 页零错误零警告，副本导出 POSTFLIGHT 与 quality_gate 均通过；中文空格路径、中文备注及 `[next]` 保留。源项目全文件哈希前后一致。未通过的质量报告也实际被导出器拒绝。成品在 `.verification/pptmaster_smoke/导入 结果/课程 源项目.pptx`，复现脚本为 `.verification/review_smoke.py`，本次实际导出与取消测试日志为 `.verification/review_smoke.log`。

GPU 完整摘要见 `../gpu_verify/reports/2026-10-07-summary.md`；可靠的原生命令输出分别保存在 `latest_native_commands.log` 和 `chinese_native_commands.log`。已验证双路大于管道缓冲区的输出、非零退出和中文/引号参数，不依赖 PowerShell 转录记录原生错误。

GPU 组合为 Python 3.10、torch 2.7.1+cu128、MMCV 2.2.0、MMPose 1.3.2，针对 MMDetection 3.3.0 版本门槛和两份官方旧权重有明确兼容处理，详情见 `../gpu_verify/README.md`。这次验证涵盖当前组合的实际推理，不代表上游全部功能兼容。

所有模型安装在 `.gpu-lab/`，主项目环境在 `.venv/`。未在参考 `F:\try\ppt-master` 中修改项目源码。当前目录没有 Git 仓库，因此未声称创建提交或推送。
