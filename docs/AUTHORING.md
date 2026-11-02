# 从资料生成 PPT、Notes 与视频

`materials2video.py` 将本地资料串联到已有出片流程：提取资料 → 大模型生成大纲 → 按模板约束逐页生成内容和详细 Notes → 输出可编辑 PPTX → 配音、字幕、视频 → 对口型数字人。桌面入口是“资料生成 PPT / 视频”页签，已有“PPT 转视频”和“数字人画中画”页签继续可用。

## 桌面使用

1. 双击项目根目录的 `launch_gui.cmd`，进入“资料生成 PPT / 视频”。
2. 添加一份或多份 TXT、MD、PDF、Word、PPTX 或图片资料。支持 JPG/JPEG、PNG、BMP、WebP、GIF、TIF/TIFF，与文字材料可混合导入。输出 PPTX 可留空，生成后按大纲标题命名，同名新任务自动编号。
3. 选择生成阶段、页数模式、讲稿长度模式和模板。页数可选“指定页数”或“按内容自动决定”，讲稿可选“指定字数”或“按页内容自适应”；主题可留空，由资料确定。
4. 顶部“大模型配置…”打开本项目共享设置，可填写模型、地址、Key 及生成参数，测试连接并保存；“图文示意图”默认自动，也可关闭。
5. 生成数字人时选择“生成视频并添加对口型数字人”，填写参考照片或视频，并直接设置位置、宽度比例和形状。`0.22` 表示画面宽度的 22%。
6. 点击“开始任务”。成功后有中文日志总结和非阻塞结果窗口，列出本次实际生成的文件并提供打开按钮；失败、取消有单独状态，不把旧文件当作本次成功。

GUI 默认“按内容自动决定”，配合详细教学规则；数字输入框禁用，模型根据资料主题、信息量、复杂度、受众和模板每页容量决定总页数；文件资料的自动详细教学按需累计，不设固定 100 页上限。日志与结果文件会显示实际页数。切回“指定页数”可填写明确总数；CLI / Python API 为兼容旧调用，省略页数时仍使用 10 页，自动模式分别使用 `--slides auto` / `slide_count=None`。

“总页数”下方的 **讲解细度按钮** 可切换“详细教学”（默认）或“简洁概览”。选择自动页数与详细教学后，先识别来源支持的独立概念、步骤、案例、错误、定位方法和验证依据，再规划页面。每个讲解单元至少有一张独立内容页，复杂单元可展开多页；程序检查单元绑定与覆盖，来源明确编号的步骤另做独立检查。目录、概览和总结不能替代教学覆盖。该机制对所有支持的材料统一生效，不设 24 页或其他内容无关的下限；自动页数仍可因材料与合理拆分变化。

指定总页数优先；显式选择简洁概览允许按核心主题压缩。CLI 使用 `--outline-detail detailed` / `--outline-detail compact`，Python API 使用 `outline_detail='detailed'` / `'compact'`。选择写入 `job.json` 并参与缓存身份，模式变化会重新规划；旧模式不会误复用新模式大纲。工作目录保存 `learning_units.json`、`learning_unit_coverage.json` 与 `outline_coverage.json` 供核对，页面与 Notes 均依据绑定单元和实际页面重新生成。

大纲采用完整分块流程：文件转正文/Markdown → 分块 → 分析第一块结构 → 生成初始大纲 → 逐块更新完整大纲 → JSON 标准化、校验与修复。结构分析只读取首块；后续每轮携带已有完整大纲、当前块原文、已读来源登记和最多 2,000 字符的累计上下文。详细自动模式逐块累计讲解单元，最终检查全部来源步骤及单元覆盖。全文都会进入分块处理，大纲阶段不先用全文摘要替代原文。

PDF 原页文字和结构图读图说明保留各自的来源 ID。分块时原页与紧随其后的同页结构图读图来源作为一个整体，能放进一块时不会被拆到相邻两块，模型分析原页时同时看到已校验的读图说明；若原页与读图合计超过块大小（例如 fast 模式），原页的来源覆盖要求会顺延到其读图所在块，不会在读到读图前强制覆盖。大纲引用某张结构图后，程序按证据为同页原页补齐来源关联，不为重复内容硬加教学页，也不重新生成已校验页面；待修和已完成的分块进度均适用。证据有两种：① 原页全文（例如只含标题的页面正文）已完整出现在同页、同图片的读图来源中，只允许空白差异，保留完整词和精确数字的核对；② 四步读图阶段的视觉模型逐字转写了“结构图以外的页面文字”（记录在 `assets.json` 的 `figure.page_text`），该转写为空或已完整出现在读图来源中，即该页没有图外正文，同时原页 OCR 须与读图一致：至少 60% 的词出现在读图或其转写中，且没有连续 4 个以上未出现的词（成句正文会触发）。只含少量 OCR 错字和残字的整页框图因此不会被当作遗漏，而图外另有正文、裁剪不完整、跨页、跨文档或未绑定该图片时不会绕过来源覆盖校验。短标题页（最多 4 行、合计 120 字符）若每一行都作为完整短语出现在同一文档的某个正文页中，也只在最近的相关页补引用。日志会明确列出恢复的来源 ID。

幻灯片类资料常会重复放映同一页。生成大纲前，程序在同一文档内识别重复页：结构图按裁剪图比对（尺寸相同，缩为 64×64 灰度后平均像素差不超过 2/255；不同的图通常相差 20 以上），文字按词对比对（至少 85% 的相邻词对出现在前文来源中，可容忍少量标点或转写差异）。讲解单元分析时会告知模型哪些来源是重复页、不要新建单元；大纲中这些来源自动补到讲解首次出现内容的所有正文页，不重复讲解，也不请求模型补页。重复页的原文和来源 id 全部保留，只影响来源关联。

`--analysis-depth fast|normal|deep` 分别使用 1,500 / 3,000 / 4,000 字符的块上限，默认 normal。沿用本地段落、行和句子自然边界，长来源段内重叠 200 字符，保持原 source id 和定位；不同段落来源可合并到一块。这是对参考包分块尺寸的本地实现，不依赖其 FAST/HYBRID 模型或 LangGraph。GUI 可在高级参数设置该选项。

`--max-source-chars` 默认 60,000，允许 4,000–1,000,000，仍控制正文与讲稿的资料摘要预算，不是文件读取截断线或页数限制。大纲按上述块大小逐块读取；已有完整大纲、模板、提示词等另占模型上下文，因此字符预算不是精确 token 上限。GUI 可在高级参数中填写例如 `--max-source-chars 120000`。

四套文件 prompt 和 JSON 修复 prompt 位于 `authoring/outline_prompts.py`，依据 `F:\ppt\ppt-outline-extraction` 的完整资料适配本项目字段、页数和来源约束。主题策划采用独立的 `Planner.generate_topic_outline(topic=..., slide_count=...)` Python API 和独立 system prompt，支持中英文。主题草稿每页 `source_refs=[]`，明确没有来源核验；它不经过文件分块，也不能直接当作有来源的文件大纲交给资料渲染流程。现有桌面/CLI 资料入口仍要求实际资料文件，`--topic` 用于指定这些资料的主题。

“图片 / 扫描 PDF 自动 OCR”默认开启。图片使用本地 PyMuPDF/Tesseract 识别中英文文字，并将原图的规范化副本纳入来源绑定的素材库；源文件不修改，EXIF 方向和透明背景会正确处理。多页 TIFF 每帧都有独立文本定位与素材引用；GIF 按静态资料处理首帧并给出提示。图中文字进入通用讲解单元、大纲和 Notes 流程。OCR 不等于照片或示意图语义理解；无可识别文字时需补充说明，不能仅凭外观猜测事实。

每页讲稿目标为 300 字，英文按词数提示模型。实际 Notes 长度由页面内容决定，不保证精确等于目标字数。模型会生成连续口播文本，页面可视正文保持简短。

中英文原图 `image` 页的图注按实际字体、换行和可用区域校验。中文仍建议约 80 字符，但完整信号名或条件能放下时不会只因超过估计字数而强制改写；实际溢出仍在导出前拒绝。中文标题、要点条数和长度、自动绘制图示的字段规则保持原样。

指定字数和“按页内容自适应”均先生成并校验全部页面内容，再独立逐页生成 Notes。讲稿参考本页正文和图示、受众、相邻页及上一页讲稿，长稿保留头尾以承接结尾的问题。目录只交代路线，过渡页简短衔接，结束页简短收束；内容页展开必要的原理、条件和步骤，避免逐字念要点或反复使用“上一页／下一页”串场。指定字数是篇幅参考，简单页面不强行凑字数；选择自适应后不统一指定字数。两种自动模式相互独立，可自动页数配固定讲稿长度，也可固定页数配自适应讲稿。

资料入口命令行使用 `--notes-words auto`，Python API 使用 `notes_words=None`；明确数字仍支持 60–3000，省略仍为 300。大纲、页面和讲稿共用本项目活动模型配置，本次明确覆盖同样有效。实际字数由模型生成结果决定，不保证一个固定范围。

命令行使用 `--slides auto` 开启自动页数，`--slides 12` 固定为 12 页；Python API 使用 `slide_count=None` 开启自动页数，省略时仍默认 10 页。自动规划的大纲也可以先校对，再继续生成 PPT：

```powershell
.venv\Scripts\python.exe materials2video.py lesson.md -o outputs\lesson.pptx --stage outline --slides auto
.venv\Scripts\python.exe materials2video.py lesson.md -o outputs\lesson.pptx --stage ppt --slides auto --outline outputs\lesson_authoring\outline.json

# 两种自动模式一起使用
.venv\Scripts\python.exe materials2video.py lesson.md -o outputs\lesson.pptx --stage ppt --slides auto --notes-words auto
```

固定页数与自动页数使用不同的缓存签名，切换模式会重新规划；相同模式与资料再次运行会复用已生成的大纲。导入编辑后的 `outline.json` 时，以该大纲实际页数为准。

自适应讲稿会分别缓存页面内容和讲稿：讲稿失败时保留已生成的页面内容及成功讲稿。讲稿缓存考虑本页、相邻页及上一页讲稿上下文，避免上下文变化后复用旧稿。已有完整输出在新一轮失败时保留。

默认模板路径：

```text
F:\BaiduSyncdisk\自媒体素材\PPT模板\PPT-Template-XHS-CN-v5.pptx
```

“PPT 转视频”与“资料生成 PPT / 视频”共用同一个模型配置窗口和顶部摘要。弹窗提供“重新读取”“测试连接”“保存设置”；“测试连接”异步请求实际模型生成 JSON，不仅查询模型列表。密码框始终不显示已保存的密钥。新填 Key 可用于本次任务，或通过“保存设置”以 DPAPI 加密保存；Key 不放入启动命令或任务产物。

## 全英文 PPT 与 Notes

在“生成到哪一步”选择 **“生成可编辑的PPT和详细备注（全英文）”**，新增展示文字和逐页详细 Notes 使用英文；完整来源图中的原有文字原样保留。该选项只生成 PPT，不启动配音或数字人。界面显示独立的“英文 PPT 模板”，留空使用内置英文版式 `clean`；后续可选择英文 PPTX/POTX。英文模板与原模板分别保存，切回原选项会恢复原模板；普通模式的默认值和生成行为不变。

```powershell
# 内置英文版式；页数与讲稿长度按内容决定
.venv\Scripts\python.exe materials2video.py lesson.md --stage ppt --english-only --slides auto --notes-words auto --template clean

# 使用之后添加的英文模板
.venv\Scripts\python.exe materials2video.py lesson.md --stage ppt --english-only --slides auto --notes-words auto --template "templates\course-en.pptx"
```

`--english-only` 与 `--stage ppt` 配合使用，输出语言固定为英文。自适应正文页 Notes 通常以 **600–1000 个英文词**为指导，按资料复杂度讲清原理、关系、步骤和限制；类比须说明对应关系与适用边界，不把比喻当作原始事实。封面、目录、过渡和结束页仍按各自职责控制篇幅。

启用“图文示意图：自动”时，PDF 中检测并提取的完整框图、时序图、表格、字节布局等结构图会放到对应讲解页；其他资料中已提取、登记的完整来源图片同样可复用。原图等比完整显示，保留文字、颜色和连线，包括原有中文标签；不为英语输出重画、改字或裁去图内信息。新增标题、图注、读图要点及 Notes 必须是英文，原图文字由英文讲解解释。Notes 按图的布局、角色、箭头、时序、字段或数值逐步展开，并说明原理、限制、易错点及有边界的生活化类比，适合直接口播。

英文模式的 `--visuals auto` 会将 Word/PPT 的临时副本通过本机 Microsoft Office 导出为 PDF，因此也能提取原生方框、连线、时序信号等矢量结构图。支持 PPTX/POTX、DOCX/DOC/WORD；需要 Windows、对应的 PowerPoint/Word 和 pywin32。转换使用独立隐藏实例、只读临时副本并禁止自动宏与外链，核对全部页数；PPT 隐藏页和逐页原始 Notes 都保留。为保护用户文档，已有对应 Office 实例运行时不会接管，需关闭该应用后重试，或自行另存为 PDF。已验证的 PDF 按源文件字节与路径缓存复用。

Office 转换后的来源定位采用实际渲染页，并使用独立的 `_pages` 引用命名空间，避免把旧“第 N 段”误当成新“第 N 页”。升级前基于 Office 段落/形状读取生成的大纲须重新生成；旧引用会明确校验失败。Office 图形页 OCR 无文本时保留整页图像交由视觉读图，无法完整交接时明确报错，不跳过该页。中文模式及关闭图示时继续使用原来的读取路线。

原图文字例外适用于该页已登记、有来源引用的源图。模板中明确标记为品牌 logo／水印的内容也原样保留，可含中文；PowerPoint 选择窗格中的名称可使用 `BrandLogo`、`BrandLogoCover`、`HeaderBrandWatermark` 等。该例外不适用于普通正文图片，也不允许新生成的正文或 Notes 混入中文。模板文字检查以实际填充后的页面为准，被替换的示例和未使用版式不会误当成输出正文。新增内容、Notes 和恢复的缓存继续接受英文校验。英文原图策略升级后，旧英文任务会按新策略重新生成并保留原成品；中文任务的缓存和原有生成方式不受影响。

英文标题、副标题、普通要点、双栏文字及原图图注的字符数用于指导起草，能否展示以实际字体、换行和文本框容量为准。完整术语、条件、优先级链和重复标签能放下时原样保留，不因超过中文模板的估计字数而强制改写。真正的文字溢出仍在导出前拒绝；要点数量、栏数、来源引用、原图完整性及全英文校验继续生效。中文页的字符限制，以及自动绘制图示内部节点、连线等结构字段的规则保持原样。

OpenAI 兼容接口的高推理强度请求遇到连接/服务错误重试，或 JSON 输出被截断时，恢复请求会临时降为 `low`，保留原模型、完整输入及原有校验，继续遵守有界重试和输出预算。成功的首次请求不受影响，保存的模型配置也不会改写。

英文任务使用独立的工作目录和缓存，切换模式保留原中文任务进度与成品。GUI 的阶段、语言和英文模板由该选项管理，高级参数中不能再覆盖 `--stage`、`--language` 或 `--template`。Python API 对应 `english_only=True`、`stage='ppt'`、`template='clean'`（或英文模板路径）。

## 资料读取与 OCR

| 输入 | 提取内容与条件 |
|---|---|
| `.txt/.md` | 完整文本；支持 UTF-8/BOM、GB18030、带 BOM 的 UTF-16/UTF-32；Markdown 首个标题用作资料标题 |
| `.pdf` | 按页提取可搜索文字并保留页码；扫描或主要由图像组成的无正文页面触发 OCR |
| `.docx` | 按原顺序读取段落、表格，以及页眉页脚、脚注和尾注 |
| `.doc/.word` | 根据文件签名识别；OOXML 文件直接读取，旧版二进制 Word 通过单独 Word 实例转换临时副本；需要 Windows、Microsoft Word、pywin32 |
| `.pptx` | 按页提取可编辑文字、表格、可读取的图表数据和 Notes；隐藏页也作为资料保留并提示 |

`.word` 不是标准 Office 扩展名，仅改扩展名不能把任意内容变成 Word 文档。原资料、原模板和人物参考文件保持只读，生成输出不得覆盖这些文件。

本机项目 `.tools/tessdata/` 已配置 `eng.traineddata` 和 `chi_sim.traineddata`，PyMuPDF 使用其内置 Tesseract 接口，无需额外安装 `tesseract.exe`。模型文件来自 [Tesseract 官方 tessdata_fast](https://github.com/tesseract-ocr/tessdata_fast)，固定版本、下载地址、SHA256 和许可证保存在该目录的 `sources.json` 与 `LICENSE`。

OCR 查找顺序为显式 `--tessdata`、环境变量 `TESSDATA_PREFIX`、项目 `.tools/tessdata/`。新机器需要一并复制语言包，或准备相同语言包并指定目录：

```powershell
.venv\Scripts\python.exe materials2video.py scan.pdf -o outputs\scan.pptx --stage ppt --tessdata F:\tools\tessdata
```

`--no-ocr` 可关闭 OCR；普通读取路线遇到需要识别的扫描页时会报错，避免丢页后继续生成。OCR 可能漏字或将“空闲”等词识别错误，因此提取结果会标明使用 OCR 的页码，关键术语、数字、图表和表格需要校对。英文自动图示模式会按上文通过 Office 完整页面导出及视觉读图处理 Word/PPT 原生结构图和嵌入图片；原中文路线仍可复用嵌入位图，需要进一步读图时可将相关页面另存为 PDF 后导入。复杂结构、手写字、公式和表格关系仍需校对。

长文本会完整切成带唯一来源 ID 的片段；超过 `--max-source-chars`（默认 60000）后，由模型分段、分层摘要，所有片段都会参与处理。该参数是模型资料上下文预算，不是只保留文件前若干字符的截断上限；摘要仍可能压缩细节，应在大纲和 Notes 校对时确认重点。

## 模型配置

默认读取本项目 `.settings/model.json`，其中保存一份活动模型的接口类型、模型名、地址与生成参数。Key 使用当前 Windows 用户的 DPAPI 加密，或通过 `api_key_env` 引用明确的环境变量。保存后下一次启动自动读取，无需其他项目目录或服务。

这台机器此前已授权的模型配置已一次性迁入本项目；运行时不再自动读取迁移来源。新机器在“大模型配置…”中设置自己的服务。DPAPI 密文不能直接供其他 Windows 用户解密，换用户时重新输入 Key 或选择环境变量方式；不支持 DPAPI 的系统使用显式环境变量，程序不会回退为明文保存。

支持 OpenAI 兼容服务、Azure OpenAI、Anthropic、Google、Ollama，以及保留兼容用途的 `any2video` 接口名。OpenAI 兼容服务可选择 Chat Completions 或 Responses。本次明确的参数优先于已保存设置；两个 CLI 共用 `--model-config`、`--provider`、`--model`、`--base-url`、`--api-key-env` 等参数。

```powershell
# 使用本项目已保存配置，仅覆盖模型名称
.venv\Scripts\python.exe materials2video.py source.md -o outputs\course.pptx --stage ppt --model your-model

# 使用另一份本项目格式的配置文件
.venv\Scripts\python.exe materials2video.py source.md --stage ppt --model-config config\model.json

# 本次覆盖：Key 从已明确设置的环境变量读取
.venv\Scripts\python.exe materials2video.py source.md -o outputs\course.pptx --stage ppt --provider openai --model your-model --base-url https://your-service.example/v1 --api-key-env COURSE_LLM_KEY

# 本地 Ollama 服务
.venv\Scripts\python.exe materials2video.py source.md -o outputs\course.pptx --stage ppt --provider ollama --model your-local-model --base-url http://localhost:11434
```

OpenAI 兼容接口用 `--responses` 开启 Responses，`--no-responses` 明确使用 Chat Completions。`--model-timeout`、`--max-tokens` 和 `--temperature` 可覆盖对应模型参数；`--reasoning/--no-reasoning` 明确开启或关闭推理，`--reasoning-effort minimal|low|medium|high` 指定强度，未设置时使用保存值。推理参数需模型支持，OpenAI 兼容请求启用推理时不发送温度参数。

模型窗口的“严格 JSON 输出”对应 `--json-mode/--no-json-mode`，要求兼容接口以 JSON 格式返回内容。当前 Agnes 接口已实际验证并启用；其他服务不支持该参数时可关闭。JSON 格式正确后仍会检查页面容量、图示结构和来源，不把连接测试通过视为整份 PPT 已通过验收。来源 id 必须选自当前请求列出的真实 id，重复引用自动去重；空数组、虚构 id 或错误类型会触发有限次模型修复。

这些字段都能在“大模型配置…”中设置。密码框留空会保留原 Key；填写新 Key 并保存后更新加密值。`--api-key-env` 的变量必须已存在，本项目不隐式套用进程里遗留的 `OPENAI_*` 模型或密钥。不要将真实密钥放入 JSON 任务、截图或命令参数。大模型用于创作，TTS 用于朗读，两者的服务与密钥分别配置。

接口不可用或模型 JSON 未通过校验时，任务明确失败并保留已完成内容，不使用假模型结果替代。已有完整且有效的内容缓存时，无需再次调用模型服务，但仍会验证配置格式。
模型接口虽成功响应但没有返回正文时，会按模型配置的重试次数重试当前请求；启用推理的 OpenAI 兼容接口在重试时临时降低推理强度，不改变输出校验或内容要求。明确拒答或内容过滤不会重试；连续空响应会明确报错并保留进度。

## 已有 PPT 的模型讲稿

“PPT 转视频”页签默认“模型生成/完善讲稿”，使用同一份项目模型配置。模型读取每页可编辑文字、表格、可读图表数据及原讲稿，结合相邻页与上一页讲稿完善 Notes；新增或改写的内容必须依据页面资料。只有图片而没有可读文字或原讲稿的页面，需要先补充图注或讲稿。

| `--notes-mode` | 行为 |
|---|---|
| `enhance` | 调用模型生成或完善选中页面的讲稿；GUI 默认 |
| `missing` | 仅为缺少讲稿的页面调用模型 |
| `keep` | 直接使用现有 Notes，不调用创作模型；CLI / Python API 默认 |

已有 PPT 的 `--notes-words` 默认 `auto`，可显式填写 60–3000；`--notes-audience` 与 `--notes-requirements` 指定讲解对象和重点。与资料入口相同的 `--model-config`、`--provider`、`--model`、`--base-url` 等参数均可用。

```powershell
# 调用模型完善 Notes，然后配音
.venv\Scripts\python.exe ppt2video.py deck.pptx --notes-mode enhance --notes-words auto --notes-audience "验证初学者" --render powerpoint --subtitles

# 只补空白讲稿，生成校对稿，暂不调用 TTS
.venv\Scripts\python.exe ppt2video.py deck.pptx --notes-mode missing --notes-words 300 --dry-run

# 使用已校对的人工讲稿
.venv\Scripts\python.exe ppt2video.py deck_edited.pptx --notes-mode keep --render powerpoint --subtitles
```

增强生成的 PPTX 位于视频 build 内，例如 `deck_build/deck_notes.pptx`，逐页缓存和校对表位于 `deck_build/notes_generation/`。原始 PPT 不被覆盖，已有页内控制标记、注释及页面/媒体/动画对象保留。模型增强的 `--dry-run` 仍调用模型，仅跳过配音和编码；`keep --dry-run` 只校对原 Notes。视频后续实际使用生成的讲稿副本。

### 已有 PPT 一次生成配音视频与数字人

“PPT 转视频”页签的“生成到哪一步”有两个选项：

- “生成 PPT 和配音视频”：默认阶段，按讲稿处理方式完成 Notes 和配音视频。
- “生成 PPT 和配音视频并添加对口型数字人”：先完成配音视频，再用同一 build 中的逐页 WAV 和时间轴调用 MuseTalk。

选择第二项后填写“数字人参考素材”，可用照片或视频，并设置位置、宽度比例和形状。默认右下角、画面宽度的 22%、圆形。此入口使用 MuseTalk 对口型；静态叠加和其他驱动仍在独立“数字人画中画”页签使用。

| PPT CLI 参数 | 含义 |
|---|---|
| `--stage video|avatar` | 默认 `video`；`avatar` 自动继续对口型数字人 |
| `--avatar-ref` | 人物参考照片或视频；实际运行数字人时必填 |
| `--avatar-pos br|bl|tr|tl` | 右下、左下、右上、左上；默认 `br` |
| `--avatar-size` | 默认 `0.22` 宽度比例；也支持驱动的比例宽高或像素宽高语法 |
| `--avatar-shape circle|rounded|rect` | 圆形、圆角矩形、矩形；默认 `circle` |
| `--avatar-output` | 可选数字人成片路径，默认配音视频同名加 `_avatar.mp4` |

```powershell
# 模型完善讲稿后，一次生成主视频与对口型数字人视频
.venv\Scripts\python.exe ppt2video.py deck.pptx --notes-mode enhance --stage avatar --render powerpoint --output outputs\lecture.mp4 --avatar-ref portrait.jpg --avatar-pos br --avatar-size 0.22 --avatar-shape circle --subtitles

# 校对优先，即使选了 avatar 也无需人像，不调用 TTS 或数字人
.venv\Scripts\python.exe ppt2video.py deck.pptx --notes-mode keep --stage avatar --dry-run
```

`--output` 始终是配音视频，上例的数字人视频为 `outputs/lecture_avatar.mp4`。完成后结果列出实际使用的 PPT、配音视频和数字人视频。PPT 入口状态保存在视频 build 的 `result.json`，数字人日志为 `avatar.log`；与资料入口的 authoring 工作目录区分。

数字人失败时保留已完成的主视频、每页 WAV、时间轴及口型缓存。修正原因后可用原参数重跑，逐页缓存会继续复用；视频合成仍可能再次执行。需要强制重建时加 `--force`，会同时重建配音与数字人片段缓存。也可把已有 MP4 和同一 build 交给独立数字人入口，仅补做后处理。`dry_run` 优先结束于校对阶段，不校验人像存在性或启动 MuseTalk；讲稿模式为 `enhance/missing` 时仍按前述规则请求模型。

## 模板与每页内容

默认 XHS v5 模板有封面、章节、正文、双栏、结尾五种布局。生成前会检查布局及容量，将标题长度、正文条数和每栏容量提供给模型；超出容量时要求模型修正，避免通过截断正文来“塞进”模板。

可指定其他 `.pptx/.potx`。通用模板需要可填写的标题和正文占位符；不满足条件会提前报错。指定原生模板时，填入新内容并保留母版、版式及样式，不把模板示例事实当成输入资料。内置 `clean` / `dark` 模板默认由本项目直接生成原生 PPTX 与 Notes，不依赖参考项目：

```powershell
.venv\Scripts\python.exe materials2video.py source.md -o outputs\course.pptx --stage ppt --template clean
```

每页 Notes 是可直接配音的详细讲解；来源引用另写成备注注释，既能溯源又不会被 TTS 朗读。模型生成 Notes 时不允许夹带 `[skip]`、`[next]` 等执行控制标记。若需手工设计逐步演示，可在生成 PPT 后编辑备注，再使用原 `ppt2video.py` 流程。

## 图文与示意图

`--visuals auto` 为默认值，模型在大纲中规划有助于讲解的图示，并在逐页生成时填写结构化节点、关系和来源。图形由确定的排版代码生成原生可编辑对象，支持：

| 类型 | 用途 |
|---|---|
| `architecture` | 模块组成、连接与信息流 |
| `flow` | 工作步骤、处理流程 |
| `sequence` | 参与者之间的交互顺序 |
| `comparison` | 两组概念或方案对比 |
| `image` | 复用资料中已登记的真实位图 |

图示页保留简短正文和详细 Notes；纯文字适合的页面仍可使用普通版式。`--visuals off` 关闭本轮图示生成，GUI 对应“图文示意图：关闭”。交互顺序依据资料中的消息关系表达；不编造照片、精确周期、测量数据或未提供的设计事实。

对比图固定两栏，每栏 1–3 条、每条最多 28 字符，栏标题最多 16 字符。超过三项的比较维度不能直接删除：可按相同维度合并相关项，或将完整事实移至同页图注（最多 80 字符）和辅助要点（最多两条、每条最多 40 字符），保留两侧对象、否定、条件、数值与单位。长英文术语可用准确中文作栏内标签，并在图注保留完整英文对应关系。发生条数、条目长度或图注长度超限时，局部修复允许同时调整 `visual.columns`、`visual.caption` 和 `bullets`，其他正确字段仍由程序保留。图题、图注、来源和各栏错误在同轮汇总，避免只修好图注后才发现栏内仍超限而耗尽重试；生成提示和修复提示共用重排规则与结构示例，所有文字继续经过长度和实际字体排版检查，不截断文本或放宽容量。

位图可来自 TXT/Markdown 的图片引用，以及 Word、PPTX、PDF 的嵌入图片。Markdown 使用 `![图注](images/structure.png)` 等本地引用，路径须位于该资料目录内，可使用子目录。仅收集实际引用的图片，不遍历无关文件夹，也不自动下载外部 URL。没有图片时可以依据文字生成有来源的示意图。

图片会登记为 `assets.json` 中的素材 ID，保留来源页/段落、尺寸和 SHA256。模型只选择已登记的素材，不能给出任意本机路径；图片保留完整内容、等比放入页面。缺少图注、无法解码、非支持位图或超出处理限制的素材会产生提示，原资料保持不变。

图片页（`image`）把原图放在左侧、2–4 条中文讲解要点放在右侧；特别宽的图改为上图下文，程序按哪种排法让图片显示更大自动选择。图注紧贴图片下方。

### PDF 结构图：原图搬运 + 中文讲解

`--visuals auto` 时，PDF 中完整的框图、时序图、字节/数据布局图、流程图、状态机、表格等结构图会被原样裁剪到新 PPT 中，每张图单独一页，并配中文讲解要点和详细口播 Notes。流程：

1. **合并逐步展开页**：录屏或动画导出的 PDF 常把同一页拆成多页逐步出现。若某页的可见内容几乎全部保留在下一页，则视为同一页的中间帧，只读取最后完整的一帧（日志会提示“第 a–b 页是第 c 页逐步展开的动画画面”），避免重复 OCR 和重复讲解。
2. **定位完整结构图**：在整页图像上区分图形元素（方框、填充单元格、线条、连接线）与文字；相邻图形聚成一组，紧邻的短标签（表头、位号、行标签、参数说明、气泡注释）并入同一张图，左右或上下对齐的多个子例合并为一张完整图；整行正文段落和其折行不并入。裁剪框中残留的正文会被刷成背景色，录屏中的激光笔红点会被去掉，原页面的整页截图不再作为素材。
3. **视觉模型读图（四步）**：① 把整页图和裁剪图交给当前配置的模型（需支持图片输入），只判断是否为结构图、图的类型、裁剪是否完整，并逐字转写整页正文（与 OCR 文字核对后用于纠正 OCR 把表格和正文混排的问题）；模型认为不完整时，只有其指出的区域里确有程序检测到的其他图形才合并扩大，标题和正文段落不会被重新拉进图里。② 按空白间隔把结构图分成最多 4 个局部、放大后逐项转写每个单元格/方框的文字、数值和填充颜色（白色也写明）——小模型看整张缩小图容易漏掉浅色填充，看放大局部则准确。③ 只依据转写文字和页面正文（不再看图）逐个示例按定义实际计算核对，再写中文图题、图注和 300–1500 字的逐步读图说明；④ 再用一次纯文字核对，把草稿里每个数值、颜色、空白格、分组位置和计算与转写逐句比对并修正（日志会提示修正了几处），避免凭印象改写事实或推算图中没有给出的中间值。读图结果按图片哈希缓存在任务目录 `figure_readings/`，重跑不重复请求；第一次判断“裁剪不完整、需合并相连图形”的决定也单独缓存（`*.recrop.json`）并在重跑时原样重放，避免模型这次判完整、下次判不完整，导致资料来源变化、大纲和页面缓存整体失效。视觉模型对“结构图以外页面文字”的逐字转写记录在 `assets.json` 的 `figure.page_text`，供大纲判断原页是否只有图内文字。录屏中的激光笔红点在整页图和裁剪图中都会被去掉。
4. **规划与生成**：读图说明作为独立来源片段（定位如“第 12 页 · 结构图 1”）参与大纲；凡是依据某张结构图讲解的内容页都会显示这张原图（逐步讲解时原图一直在画面上），没有任何页面讲到的结构图会自动补一页（自动页数时）。逐页生成时把原图一起发给模型，生成 2–4 条中文读图要点（过长的要点由程序按逗号/分号拆分，不删文字）；讲稿按“先说图回答什么问题 → 怎么读 → 逐部分讲解 → 类比 → 易错点 → 结论”的方式口语化展开，自适应字数下通常 700–1500 字。

模型不支持图片输入时会提示并继续：结构图仍随所在页提供，讲解以页面文字为准。纯文字 PDF、Word、Markdown 等不受影响；`--visuals off` 同时关闭结构图提取。

```powershell
.venv\Scripts\python.exe materials2video.py lesson.md --stage ppt --slides auto --notes-words auto --visuals auto
.venv\Scripts\python.exe materials2video.py lesson.md --stage ppt --visuals off
```

## 分阶段生成与大纲编辑

以下为资料入口 `materials2video.py` 的阶段；已有 PPT 入口只提供前述 `video/avatar` 两个阶段。

| `--stage` | 结束位置 |
|---|---|
| `outline` | 完整资料解析、PPT 大纲 JSON 和可读 Markdown |
| `ppt` | 大纲、逐页内容、详细 Notes、可编辑 PPTX |
| `video` | PPT 与配音视频、SRT、章节和视频 build；默认阶段 |
| `avatar` | 完整配音视频加同步口型数字人；默认驱动 MuseTalk |

```powershell
# 先明确受众与重点，生成 8 页大纲
.venv\Scripts\python.exe materials2video.py lesson.md reference.pdf -o outputs\lesson.pptx --stage outline --slides 8 --topic "复位验证" --audience "初级验证工程师" --requirements "重点讲清检查点，避免引入资料没有的数据"

# 编辑 outputs/lesson_authoring/outline.json 后继续；其他资料与内容参数应保持一致
.venv\Scripts\python.exe materials2video.py lesson.md reference.pdf -o outputs\lesson.pptx --stage ppt --slides 8 --topic "复位验证" --audience "初级验证工程师" --requirements "重点讲清检查点，避免引入资料没有的数据" --outline outputs\lesson_authoring\outline.json

# 继续视频和数字人时，沿用同一批资料、输出名及生成参数
.venv\Scripts\python.exe materials2video.py lesson.md reference.pdf -o outputs\lesson.pptx --stage avatar --slides 8 --topic "复位验证" --audience "初级验证工程师" --requirements "重点讲清检查点，避免引入资料没有的数据" --outline outputs\lesson_authoring\outline.json --avatar-ref "F:\BaiduSyncdisk\自媒体素材\我的照片.jpg"
```

编辑 `outline.json` 时可以调整标题、`content_points`、页序与页数。`index` 必须从 1 连续编号，`source_refs` 必须引用当前 `sources.json` 中存在的片段 ID，`layout` 必须属于模板可用布局。导入大纲的实际页数优先于 `--slides`；该参数只约束新生成的大纲。`outline.md` 是阅读版，修改它不会改变生成输入。

## 逐页编辑 Notes，再继续出片

资料生成到 `ppt` 阶段后，结果窗口提供“编辑逐页备注…”。编辑器左侧选择页面，右侧修改口播稿；切换页面会保留尚未保存的文字，并显示当前页字符数和未保存页数。已有 PPT 可从“PPT 转视频”页签进入同一编辑器。

- “保存到当前 PPT”只更新备注。
- “另存 PPT…”保存到另一个 PPTX，后续编辑以新文件为准。
- “保存并继续生成视频”先保存，再切到“PPT 转视频”并开始任务。

继续视频时自动设置 `notes_mode=keep`，清空上个任务的输出 MP4、build 和高级参数，以刚保存的 PPT 重新计算默认位置。如果从“PPT 转视频”页编辑，则保留该页当前选择的 `video/avatar` 阶段及数字人设置；从资料页进入时沿用选定的 TTS 后端、音色和渲染方式，转换阶段先设为配音视频。这样会使用人工校对稿，模型不会再次重写它。需要保留生成稿版本时，先“另存 PPT…”再继续。

`-o/--output` 用来显式指定 PPTX 名称；留空时按大纲 `title` 命名，可用 `--output-dir` 更换默认 `outputs/` 目录。视频另用 `--video-output`，数字人另用 `--avatar-output`；未设置时分别为实际 PPT 同名 `.mp4` 和 `_avatar.mp4`。文件名中的系统不允许字符会被清理。不要把 MP4 路径填到输出 PPTX 字段。

新任务遇到同名 PPT、视频或其他成品时，会采用 `标题 (2).pptx`、`标题 (3).pptx` 等版本，配套输出一起使用该名字。同一任务的内容、缓存及输出未变化时，续跑复用已分配名称。显式 `-o` 保留用户指定的名字；若目标已有不属于本任务的 PPT/成品，同样自动编号。显式自定义视频或数字人输出已存在且不属于本任务时，提前报错并要求选择新路径。

```powershell
# 根据大纲标题自动命名，并把最终路径交给其他程序
.venv\Scripts\python.exe materials2video.py lesson.md --stage ppt --output-dir outputs\courses --result outputs\course_result.json
```

## 工作目录、缓存与续跑

输出名留空时的默认目录结构：

```text
outputs/
  <大纲标题>.pptx
  <大纲标题>.mp4
  <大纲标题>_avatar.mp4
  .authoring/jobs/<首份资料名-路径散列>/
    sources.json          原始资料提取、来源和警告
    assets.json           图片素材和来源登记
    assets/               本次资料的可用位图副本
    outline.json          可编辑的大纲
    outline.md            可读大纲
    outline_progress.json 首块结构、已确认单元和最后一个完整通过校验的分块大纲
    contents/001.json     自适应讲稿模式的已校验页面内容
    slides/001.json       每页内容及 Notes，逐页成功即保存
    slides.json           本次全部页面
    notes_review.md       逐页讲稿校对表
    job.json              公开模型参数和任务约束，不含密钥
    cache.json            内容签名与缓存状态
    result.json           当前状态、已完成产物及失败原因
  <大纲标题>_build/       既有视频流程的页面图、音频、时间轴和缓存
```

默认资料工作目录由资料名称及完整输入路径列表的散列确定，标题改变不会丢失该任务的已生成草稿。显式 `-o outputs/lesson.pptx` 时，未另指定工作目录则仍使用 `outputs/lesson_authoring/`，兼容原有用法；上面的分阶段示例因此可以直接编辑该目录的 `outline.json`。

`--build` 指定资料创作工作目录，`--video-build` 指定视频中间目录；这两个目录用途不同。数字人阶段自动使用本次视频流程实际返回的 build，保证逐页 WAV 与时间轴对应。

工作目录的 `result.json` 返回实际 `title/output/work_dir`，完成对应阶段后增加 `pptx/video/avatar`。`output` 在仅生成大纲时只是预定 PPT 路径，应以阶段对应的实际产物字段为准。`slide_count` 为实际页数，`notes_char_counts` 为逐页讲稿实际字符数（包括标点，与英文词数不同）。

CLI 的 `--result 路径.json` 在成功后原子写入同一份结果，便于程序读取真实文件名。GUI 为每次任务使用唯一临时结果路径，避免读取上一次成功结果，并在主线程显示中文总结、结果窗口和“打开”入口；窗口不阻塞后台工作。

缓存签名包含完整资料、模板文件内容、来源图片签名、图示模式、公开模型设置、生成约束和大纲内容。资料或模型参数改变会重新生成；编辑大纲后会重新细化页面。失败时成功页面立即保留，再次运行复用通过校验的内容和已分配输出名。仅更换 API Key 不会使内容缓存失效。`--force` 强制重新生成模型内容、配音及数字人。

逐块结构、讲解单元和大纲的已校验进度立即写入 `outline_progress.json`。只有当前块完整大纲通过校验后才推进块索引；失败后重跑从该块继续。全量单元识别完成后另存 `learning_units.json`，避免把部分台账误认为全文结果。缓存同时核对完整输入、模型、约束、分块模式和 prompt 流程版本；旧单轮大纲会重新规划，`--force` 忽略分块进度。

每阶段复用现有服务重试和 token 截断恢复；JSON 不合法或内容未通过校验时，调用专用 JSON 修复 prompt。普通修复耗尽后实际调用备用错误恢复 prompt 一次（该恢复请求仍受配置的 JSON 修复次数限制），保留本次语言、固定页数、真实引用和教学单元约束。不会套用参考示例的 3–5 页，不会静默跳块或以占位大纲报告成功；恢复仍失败时保留进度并报错。鉴权、连接、额度等服务错误使用原客户端策略，不能靠大纲恢复 prompt 解决。无模型的启发式占位回退未启用。

自动详细教学的单元缺页采用专门修复：若上轮已有该单元的合法正文页，且本轮单元台账完全未变，直接原样恢复旧页，不调用模型。新单元缺页、单元已更新或页面绑定有误时，仅请求受影响页面，其他页由程序保留；补页后重新检查来源、模板和单元覆盖；累计页数不设固定 100 页上限。局部请求初始输出最多 2,048 tokens，截断恢复最多 4,096，初次连接/读取超时最多 90 秒，单次请求不叠加服务重试，JSON 修复至多一次；备用恢复也只处理同一组页面。原模型配置不变。每组局部修复成功后立即保存待修草稿，超时后再次运行只继续剩余缺页，不重写整份大纲。已启动的任务使用启动时加载的代码，要立即应用更新可停止后重新开始，无需使用 `--force`；旧的已校验分块进度继续复用。

自动详细教学已有大纲达到 12 页，或累计台账达到 12 个单元时，后续块直接采用增量更新：程序复制已校验大纲，逐字段比较台账，仅为新增或变化的单元生成页面，再组装完整结果。保留未变化页面及现有导航，不再要求模型重复输出几十页完整 JSON，避免长稿截断后扩大到 32K/64K 并重生成全稿。每个补页即时保存；全局来源、编号步骤或页数检查仍未通过时明确报错并保留草稿，不退回整稿重写。固定页数、简洁模式和短稿继续原有策划流程；12 是请求拆分阈值，不是目标页数。

讲解单元台账同样增量更新：从第二块起，模型只输出本块新增的单元和需要修订的已有单元（沿用原 id，只写需要更新的字段），未输出的已有单元及其来源由程序原样保留，没有变化时返回空数组。台账不再随块数线性增长地整体重写，避免后期单次响应过长、被网关在约 100 秒处断开而反复重试失败。若新资料与已有单元是同一知识，可只返回 `{"id": 原 id, "source_refs": [新来源]}`；这种只增加来源的更新会保留该单元已校验的页面并补上引用，不重新生成。讲解单元的 `facts` 上限仍为 4 条、每条 200 字符；模型给出更多条时，程序按原顺序把相邻事实无损合并（原文逐字保留，只加分隔符），合并后仍超限才进入 JSON 修复，不删减事实。

自动详细教学还会局部恢复“已读但未进入台账或页面”的技术来源。程序先做上述有据的来源关联；仍未覆盖的来源中，结构图读图来源先于其原页处理，读图补页后原页通常可按证据关联，无需再请求模型。若台账已有相关单元，仅补充该单元的有据页面；若整个来源被漏读，仅针对该来源识别补充单元，再按现有局部补页流程生成正文页。补充单元使用独立 id，不覆盖已有单元，不把缺失引用硬塞给无关页面；原文不清晰处保留不确定性，不猜测。

单来源恢复先区分技术正文、图示标签和混合资料。若遗漏来源仍是带 OCR 噪声的原页，且关联了四步读图阶段校验过的同文档、同页完整原图，会提供已读的读图说明和图片转写作为核对依据，并在日志中说明；若原页正文已由视觉模型转写（与 `figure.page_text` 一致），则按普通技术正文生成讲解页，不使用逐字摘录模式。纯框图标签只整理为一页概览，不能把每个模块名各拆成一课，或从 OCR 推演模块原理；模型若按标签分成多个单元，程序合并为一个概览。混有独立正文条件时仍按任务分组保留，不能因为同页有图而把正文当作标签丢掉。纯标签或关联原图的恢复中，模型只需给出逐字摘录（`source_quotes`），分组、列表标点和长度由程序整理：程序核对原文或同页原图读图的完整词、完整数值边界后，将短标签以顿号合并、句子单独成条，每条最多 150 字符；过长的摘录按标点拆成连续的原文片段，不截断，事实超过 4 条时续为下一单元。无法逐字核对的摘录（如自动纠正的拼写、部分数值、模型改写）被排除并在日志列出，不作为事实；只有完全没有可核对依据时才进入 JSON 修复。页面明确提示不能自行补全的功能、条件和连线；有据概览页与单元同时保存，不再请求模型从标签推演架构。单来源分析初始输出最多 4,096 tokens，截断恢复最多 8,192，单次连接/读取超时最多 90 秒，服务重试遵循原配置，失败响应写入 `rejected/outline-source-*.json`。其他普通正文的成功分析先保存台账，每张补页成功立即保存草稿，超时重跑不会重复已完成的分析和补页；后续块、完整台账缓存和最终来源检查保留这些补充单元。整稿仍须通过真实来源、步骤和单元覆盖检查；自动详细教学的累计页数与单元台账不设固定 100 个上限，单次模型请求继续按小批量生成；固定页数和简洁模式不自动增加教学页，原有详细中文 Notes 生成不变。

自动详细教学的单个缺页单元只请求一张完整正文页，覆盖该单元的全部事实、条件与边界，不给每句话单独拆页；多单元绑定修复仍按各独立任务拆页。补页前为所有待补单元各预留一页。旧草稿已因重复展开耗尽页数时，仅将同一单元的纯文字大纲页无损整理到每页最多八条要点：原页面标题、全部原要点、来源与图示说明逐字保留，不合并不同单元，不删除图示页或导航。整理结果先保存再继续请求；无页数压力时原有页面保持不动。恢复多张旧页时也必须保留后续单元的预算。100 页仅作为同单元重复文字页无损整理的触发阈值；整理后完整内容仍超过 100 页时继续新增页面，保留独立单元、图示与全部事实。

来源覆盖区分教学正文与明确的宣传尾注：同一文档末尾相邻的 Markdown 加粗“关注…”文案及斜体学习宣传口号，若独立落在一个来源段中，不强制为该段生成教学页或虚构引用。原始正文、分块和合法来源 id 全部保留；混有技术内容的段落、短技术结论、没有关注上下文的单独语句、非末尾文案及其他文档的宣传不享有该例外，已有页面来源仍须保留。

局部补页、JSON 修复与备用恢复使用独立的本组页面合同和正文示例，不嵌入整稿生成规则或封面示例。程序固定本组页码与 `slide_type=content`；仅请求一个已确认单元时，省略/空的绑定及该唯一 id 的重复或单值写法会统一为单元素数组。明确填写的未知 id、多单元请求中缺失或空的绑定及虚构来源仍被拒绝，不自动猜测事实或引用。失败响应记录到 `rejected/outline-local-*.json`，包含实际字段值、允许的单元 id 和 prompt 版本，以便定位；有效分块进度与其他已确认页面继续保留。若局部请求因连接或读取超时失败，且原模型配置允许服务重试，会只对本组重试一次，并使用原配置的超时时间；输出预算不变，单次请求不叠加服务重试。原配置重试次数为 0 时不自动重试。

模型请求会显示本次输出预算和连接/读取超时，每等待 30 秒补一条状态日志，并显示服务重试、token 截断恢复和结构修复的原因与次数。等待提示表示程序仍在等待完整响应，不能据此确认远端模型的推理进度；600 秒超时按每次连接/读取计算，重试会增加总等待时间。

“模型输出自动修复中”表示单次输出待修复，任务正在继续，并非任务已退出；只有最终重试仍未通过才报告任务失败。页面 prompt 的返回示例直接包含已规划的图示及内层 `visual.source_refs`，提醒模型完整填写两个层级的来源数组。缺省、null、空数组或虚构 id 仍会触发修复，程序不会自动把全部页面来源套到图示上。生成子程序在每次开始任务时加载代码，这类 prompt 或日志更新无需重启 GUI；已经启动的任务使用启动时加载的代码。
模型服务返回 HTTP 429 时，优先遵循 `Retry-After` 的秒数或 HTTP 日期；没有该提示时从 30 秒开始退避，日志会显示等待时长，重试次数仍受原模型配置限制。这也覆盖内部关闭服务重试的局部补页和字段补丁：等待后只重试当前小请求，不重做全稿，不将 429 送入 JSON 错误恢复。长冷却期间持续显示剩余等待时间。服务明确返回余额耗尽、计费上限或 `insufficient_quota` 等信号时不会反复重试，而是提示检查模型服务账户。服务要求的等待超过配置超时时会明确停止并保留进度。再次运行仍复用已经完成的内容和讲稿。

同一对图示节点之间有多条连接时，排版器为连接标签预留足够的横向空间，并为并行连接分配独立线路；允许多个连接使用相同文字，保留每条连接的方向和内容。超出页面容量的图示仍须通过布局校验，不能靠删除标签或关闭重叠检查生成。
跨越多列的返回连线会在正向图示外预留独立通道，避免穿过中间节点及其连接标签；预留空间先计入节点排版，保持全部文字与方向，过密时仍明确要求分组或拆页。

图示排版由程序负责，不交给模型猜。默认布局未通过几何校验时，程序先确定性地尝试其他排法，再请求模型修改：外侧绕行通道；flow 图还会尝试按连线关系重排蛇形顺序，让相连节点相邻（例如分支后在 IDLE 汇合时，把“完成”和“复位取消”分别放在 IDLE 两侧），以及改用分层列布局。新增的备选布局只有同时满足以下条件才采用：标签互不重叠、连线不穿过任何节点、连线不穿过任何标签；原有的外侧绕行重试保持原通过标准作为最后选择。architecture 图的列表达发起端、互联、目标端等层次，不会折成蛇形。逐层树状的图（每个下层节点只连接上一层的一个节点，最多三层，例如一个中心概念连向五个维度）还可以改为自上而下排布：父节点在上，子节点在下一行横向排开，连线从父节点经一条横向分支线落到各子节点，标签放在各自竖线旁。原先的左右分层会把子节点竖着叠在同一列，五个带说明的子节点每个只分到约 0.4 英寸高，而节点标题加一行说明至少需要 0.47 英寸，说明缩到一个字也放不下。同一输入每次得到相同版面，预检与导出一致；节点、连线、标签、方向和文字均不改动。全部排法都失败时，报错会给出明确的修改方向，而不是反复要求缩短：标签压住节点时，指出被压住的节点，并建议按流程顺序排列节点、减少跨越或汇合连线；节点放不下时，给出可用高度和最少所需高度，说明原因是并列节点过多。

页面 prompt 与校验器共用 `authoring/content_contract.py` 中的容量计算，合并页面结构和模板约束后取更严格值。例如模板允许 4 条、每条 50 字符时，图示页的实际预算仍是 0–2 条、每条 1–40 字符，副标题最多 26 字符。页面校验集中反馈相互独立的图示、正文和模板错误，数量超限时也检查各条文本长度，减少修复一个字段后才发现另一个问题的来回请求。保持稳定、等待或本地检查等内部行为放入图注或简短要点，不能伪装为当前不支持的自环或编造另一端。

多条技术结论超过模板 `closing` 的正文总量时，大纲校验会选择模板已有的 `content` 版式，保留 `slide_type=conclusion`、页数及全部内容；简短致谢页保持原版式。这也适用于已缓存大纲的恢复。仅发生此类版式调整时，未变化页面的有效正文缓存继续复用。模板容量错误会报告当前字符数、分隔符成本与超出量，只修复实际出错字段，不扩大模板容量或截断内容。

字符数包含英文每个字母、数字、空格和符号；反馈会指明实际长度和出错项的位置，不能把信号名按一个英文词计算。可定位的字段错误采用 JSON 局部补丁修复：例如仅图注超长时只接受 `visual.caption` 的更新，程序保留已经正确的标题、正文、节点、连线和引用；修复连线时允许连线及图注一起调整以完整承载事实。模型即使返回其他字段的改动也不会替换它们。首次字段补丁连接/读取超时最多 90 秒；若连接或读取超时，且原模型配置允许重试，则使用原配置超时仅重试当前补丁一次，保留原页面与字段掩码，输出预算不变。该恢复与 429 冷却重试共享原配置的服务重试总预算，原配置重试次数为 0 时不恢复；常规请求不叠加外层重试。补丁合并后重新运行全部校验；后续几何等无法准确定位的错误回到整页有界修复。不会绕过来源、容量或布局检查，不能保证任意模型输出一定有效。

未通过校验的模型页面单独保存在任务工作目录 `rejected/content-<页码>-<随机编号>.json`，记录完整候选数据和实际错误，不计入成功页面缓存；只有所有检查通过后才保存到 `contents/`。这使后续错误可以用真实候选直接复现。程序不会通过截断正文、删除事实、清空图示或扩大页面容量来自动放行。

模板文本框的容量校验按该文本框实际使用的字体测量文字宽度，借用 PPT Master 的字形测量方法（FreeType 测量前进宽度，不计字距）。字体按“文字片段 → 文本框样式 → 版式与母版占位符 → 母版文字样式 → 主题字体”的顺序确定，按字体文件中全部语言的名称匹配本机已安装字体，`微软雅黑` 与 `Microsoft YaHei` 视为同一字体。中日韩全角字符按 1 em 计算，其余字符按实际字形测量。原先所有西文字符一律按 0.56 em 估算：`DONE`、`MMIO` 这类大写术语会被低估约 20%–40%，成片可能溢出；`rst_n/clk_i` 这类窄字符会被高估，放得下的内容被退回模型改写。字体未安装时，依次退回 PPT Master 内置宽度表和原估算。超限反馈会给出实测所需行数和文本框高度，内置 clean/dark 模板及其 SVG 导出也按微软雅黑测量换行。

每份成品在发布前还会经过两项检查。一是本机字体：页面文字用到但本机未安装的字体，会连同页码写入日志，PowerPoint 会用其他字体代替，因此提醒成片的字形和宽度可能不同。二是用 PPT Master 的 `pptx_delivery_check.py` 只读检查包结构：发现结构错误（关系指向不存在的部件、部件重复、ZIP 损坏等）时不发布，原有文件保持不变；隐藏页、外链媒体等提示写入日志；检查器本身无法运行时只提醒，不阻断出片。检查结果保存在本次渲染目录的 `deck_quality.json`。

局部字段修复展示仅含待修字段的完整嵌套 JSON，而不是让模型从整页对象猜补丁结构；例如 `visual.columns` 必须返回 `{"visual":{"columns":[...]}}`。正确字段仍由程序保存并合并，全部校验继续执行。补丁中每个待修字段都必须出现，需要清空时显式返回 `[]` 或 `""`；省略字段会被拒绝并提示这一点。对比栏条目的修复建议控制在 24 字符以内，为 28 字符硬上限预留余量，英文逐个字符计算，不能通过删事实或截断文字凑数。

顶层 `columns` 只属于 `two_column` 页，其他版式由程序确定性处理，不再请求模型修补这个唯一合法值为 `[]` 的字段。模型常把 comparison 图示的 `visual.columns` 镜像到顶层 `columns`：已在标题、正文或图示中出现的文字直接去除；页面上没有的新事实按“栏标题：条目；条目”追加到 `bullets`，继续接受正文容量校验和局部修复，不丢弃事实。后续补丁基于这份已规范化的页面合并，图示被精简后旧镜像也不会重新出现为重复正文。

大纲、页面和 Notes 分别读取 `skills/dv365-ppt-generation/references/` 下对应的阶段规则，并记录内容签名；规则修改只刷新受影响阶段及其后续依赖。升级前已校验的大纲和正文优先保留，旧固定字数任务的正文可迁入独立内容缓存，只重新生成 Notes。若要让既有页面也采用新规则，使用 `--force`。原始 LandPPT API skill 完整保存在 `skills/landppt-ppt-generation/`，不参与本地模型请求或自动执行。

该目录中的 `system.md` 为各阶段共享事实与输出约束，`repair.md` 只在结构或容量校验失败后参与有界修复；两者也计入各阶段的缓存签名。上游全部 prompt 的原文、SHA-256 和逐文件适配映射在 `references/landppt-prompts/`，保留作来源参考，不直接导入依赖 LandPPT 服务的 Python 类。

PPT Master 完整包保存在 `skills/ppt-master/`，完整性清单和映射见 `references/ppt-master-skills/`。本地规则采用关系先于图形、场景按理解步骤划分，以及最终页面语义覆盖。Notes 请求会收到实际页面的可见信息组，包含正文、分栏、图注、节点细节与连线方向；要求讲清各组独立含义，片段增强仍限定当前段。源包脚本与素材不会自动执行或绕过当前图示类型和来源白名单。

模型返回 token 截断标记时，先检查正文是否为完整且通过本阶段校验的 JSON；真正截断的 JSON 最多自动重试两次，每次将该请求的输出预算翻倍，自动增长到 65,536 为止。用户原本设定更高的预算会保留。恢复过程不修改保存的大模型配置或任务缓存身份，已完成页面可继续复用。其他不完整原因和校验错误仍按各自规则处理，不使用缺字段或未通过校验的结果。“大模型配置 → 输出 Token 上限”以及 `--max-tokens` 可设置明确的更大值，程序范围为 256–200,000，实际可用范围以模型服务为准，不能配置无限大。

视频编码仍会按实际参数执行，TTS 和数字人片段分别沿用原流水线的缓存；不要把模型缓存命中理解为整个视频完全无需重新合成。失败的 `result.json` 标记为 `failed`，不会把上一次输出当作本次成功。

数字人子进程的完整日志保存为当前资料工作目录下的 `avatar.log`，同时实时显示在界面；`result.json` 中的 `avatar_log` 指向该文件。失败信息会包含实际错误的末尾内容和日志路径。

若主视频已完成、仅数字人阶段失败，可以直接切到“数字人画中画”页签，输入已有 MP4、对应 `<输出名>_build/` 和参考照片后开始，无需再生成 PPT、配音或主视频。Windows 桌面入口更新后需重新打开 `launch_gui.cmd`，新进程才会使用修复后的启动方式。

## 视频与数字人参数

配音会在每个口播段读取项目 `config/pronunciation.json`，统一处理十六进制逐位读、专业缩写拼读和用户追加的规则。资料入口与已有 PPT 入口共用该文件，保存后下一段生效；PPT/Notes/字幕保留符号原文。规则格式、追加示例与缓存说明见 [PRONUNCIATION.md](PRONUNCIATION.md)。

三个 GUI 页签均提供“视频编码”和“视频 CPU 线程”。默认“自动（优先 GPU）”对应 `--video-encoder auto`：先以实际编码验证 NVENC，可用时使用 GPU，运行失败后最多回退 CPU 重试一次。`nvenc` 要求 GPU 编码成功，`cpu` 明确使用软件编码。

`--cpu-threads` 默认 4，范围 1–32，分别约束 FFmpeg 解码、滤镜及 CPU 编码；程序可能有多个输入或线程池，因此不能理解为整个进程总共只有 4 个线程。该设置控制视频处理，MuseTalk 推理仍按模型的 CUDA 环境运行。

```powershell
.venv\Scripts\python.exe materials2video.py lesson.md --stage avatar --avatar-ref portrait.jpg --video-encoder auto --cpu-threads 4
```

资料 CLI 会把这两个顶层参数同时传给配音视频和数字人阶段。覆盖范围包含 PPT 主编码、片头片尾/拼接及数字人归一化、黑场、待机和最终合成；回退时会统一重编本次已生成的归一化片段，保持后续拼接一致。显式选择 CPU 的方式为 `--video-encoder cpu`。

静态 PPT 主编码在 `preset=medium` 时，为 NVENC 使用 `p1`，CPU 仍用 `medium`；显式 `p1–p7` 可以锁定 GPU 预置。片头片尾和动态素材继续按原预置映射。本机基准显示主要收益为降低 CPU 开销，静态 PPT 耗时接近原全核 CPU，短片归一化的 GPU 耗时反而略长。不要以占用更多 GPU 或更少 CPU 推断整片必然更快，具体证据见 [PERFORMANCE.md](PERFORMANCE.md)。

两个生成页都有可编辑的音色下拉框。列表随 `edge/openai/azure/cmd` 后端独立切换，Edge 提供常用中文男女声、方言和英语，并可用“刷新音色”异步取得在线完整列表；刷新失败保留现有选项。Azure 使用独立预设并受服务区域支持范围影响；OpenAI 使用对应音色名，其他兼容服务或 `cmd` 可直接填写服务自己的 ID。界面显示名称会转换成实际音色 ID 传给 CLI。

常用视频参数可直接传入，例如 `--voice`、`--tts-workers`、`--subtitles/--no-subtitles`、`--bgm`、`--intro`、`--outro`、`--preset-vertical`。其余现有视频参数通过 JSON 对象传入：

```json
{
  "tts": "edge",
  "voice": "zh-CN-YunxiNeural",
  "tts_workers": 2,
  "video_encoder": "auto",
  "cpu_threads": 4,
  "subtitles": true,
  "lead_in": 0.5,
  "lead_out": 0.8
}
```

```powershell
.venv\Scripts\python.exe materials2video.py lesson.md -o outputs\lesson.pptx --video-options video_options.json
```

数字人常用参数为 `--avatar-ref`、`--avatar-driver`、`--avatar-shape`、`--avatar-pos` 和 `--avatar-size`；完整 `avatar_pip` 参数可放入 `--avatar-options avatar_options.json`。JSON 字段使用下划线，例如 `musetalk_batch_size`、`driver_cmd`、`driver_cwd`。参数文件中的素材路径相对该 JSON 文件解析。不要在数字人参数中覆盖 `video` 或 `build`，它们由工作流传递。

GUI 的资料数字人阶段默认使用 MuseTalk，并在阶段选项下直接显示参考素材、右下/左下/右上/左上位置、宽度比例及圆形/圆角矩形/矩形形状。“同步口型”指按生成的配音提前完成口型计算并输出视频，不是麦克风直播。选 `static` 只叠加静态或待机素材；已有数字人视频和外部口型命令继续由原驱动支持。

VAE 后处理在 CUDA 上进行像素量化和通道转换，CPU/测试替身保留原实现，上游源码不变。其实现哈希参与缓存，因此本轮升级后会按新签名重建一次口型片段，原缓存文件保留。之后同版本续跑继续使用逐页缓存。

## Python API

```python
from authoring.workflow import run_workflow

result = run_workflow(
    [r"F:\materials\lesson.md", r"F:\materials\reference.pdf"],
    output=None,                     # 根据大纲标题命名；也可明确指定 PPTX
    output_dir=r"F:\output",
    template=r"F:\BaiduSyncdisk\自媒体素材\PPT模板\PPT-Template-XHS-CN-v5.pptx",
    model_config=None,              # 使用本项目已保存模型设置
    slide_count=10,
    notes_words=300,
    visuals="auto",
    stage="avatar",
    video_options={"render": "powerpoint", "subtitles": True, "tts_workers": 2,
                   "video_encoder": "auto", "cpu_threads": 4},
    avatar_options={"driver": "musetalk", "ref": r"F:\materials\portrait.jpg",
                    "video_encoder": "auto", "cpu_threads": 4},
    progress=print,
)
print(result["pptx"], result["video"], result["avatar"])
```

`llm_overrides` 可传 `provider/model/base_url/api_key/api_key_env/use_responses_api/max_tokens/temperature/timeout/enable_reasoning/reasoning_effort` 等本次覆盖；`model_config` 指定本项目格式的配置 JSON，省略使用默认文件。其余常用关键字为 `topic/audience/requirements/language/work_dir/outline_file/force/ocr/tessdata/max_source_chars/output_dir/visuals`。失败抛出异常，成功返回当前阶段真实产物；只有已完成的阶段才有对应 `pptx`、`video` 或 `avatar` 字段。模型设置和已有 PPT Notes API 见 [INTEGRATION.md](INTEGRATION.md)。

Python API 或单独的选项 JSON 使用 `video_encoder/cpu_threads` 字段；需要对两阶段使用相同覆盖时，分别填写 `video_options` 与 `avatar_options`，如上例。

## 实际验收材料

以下为此前已验收的样例；本轮图文、命名与界面更新的实际验收另见 [VERIFICATION.md](VERIFICATION.md)。

自动页数已实测由模型规划并生成 [12 页 PPT](../outputs/auto_pages/reset_auto.pptx)。自适应讲稿另用已有的 3 页大纲实测，封面、内容页、总结页分别为 172、514、294 个字符：[PPT 与 Notes](../outputs/adaptive_notes/reset_adaptive.pptx) · [讲稿校对表](../outputs/adaptive_notes/reset_adaptive_authoring/notes_review.md)。PPT 渲染、Notes 写入及再次运行缓存复用均已验证；详情见 [VERIFICATION.md](VERIFICATION.md)。

本机已跑通真实模型调用、默认模板 PPT 生成、逐页 Notes、配音视频和 MuseTalk 数字人：3 页、283.16 秒。两份视频均为 1920×1080、25 fps、7079 帧，完整解码通过；添加数字人前后音轨 SHA256 一致。每页中点抽帧与对应幻灯片图对齐，模板的 10 个母版、版式和主题 XML 保持原样。

- [生成的 PPTX](../outputs/materials_flow/reset_course.pptx)
- [配音视频](../outputs/materials_flow/reset_course.mp4)
- [同步口型数字人视频](../outputs/materials_flow/reset_course_avatar.mp4)
- [任务结果](../outputs/materials_flow/reset_course_authoring/result.json)
- [详细讲稿](../outputs/materials_flow/reset_course_authoring/notes_review.md)
- [逐页画面、音轨与文件校验结果](../.verification/materials_final_qa.json)

真实 .doc/.word 转换和纯扫描中英文 PDF OCR 也已单独验证。自动测试覆盖资料读取、模型输出结构、模板容量、工作流顺序、缓存、失败续跑和输入保护；测试数量与完整出片验收以主项目验收记录为准。

## 开发参考与许可证

内容策划参考 `F:\Projects\LandPPT\src\dv365\services\prompts\outline_prompts.py`、`content_prompts.py`、`speech_script_prompts.py`，模型协议参考 `src\dv365\ai\providers.py`。本项目据此实现自己的提示词与客户端，见 `authoring/prompts.py`、`authoring/llm.py`；LandPPT 原项目采用 Apache 2.0 许可证。普通运行不读取它的配置或调用其 Web 服务。

视觉规划、原生导出与质量检查参考 `F:\Projects\ppt-master\skills\ppt-master\`，原项目采用 MIT 许可证。指定模板和内置模板默认由本项目渲染。只有明确调用可选的 PPT Master 再导出桥接，才需要它的源码与运行环境。

为兼容明确使用旧集成的脚本，保留 `load_landppt_config()`、`use_landppt=True`、`--landppt-root` 等显式入口，以及 `master_root` / `--ppt-master-root` 可选导出路径。这些均不是当前 GUI 或默认流水线的使用前提。参考源码、原始资料和原始模板不被修改。
