# 资料 / PPT 转讲解视频

从 TXT、Markdown、PDF、Word、PPTX 或 JPG/PNG/BMP 等图片资料出发，调用接入的大模型生成大纲，再按指定模板生成可编辑图文 PPT 与逐页详细 Notes，接入配音、字幕、视频及对口型数字人流程。已有 PPTX 可先由模型生成或完善讲稿，再一次生成配音视频和对口型数字人视频；也可直接使用已有 Notes。当前版本为 `materials2video.py` 0.4.2、`ppt2video.py` 0.8.0、`avatar_pip.py` 0.5.0；桌面入口为 `desktop_gui.py`。

`artifacts/` 是收到的原始参考材料，保持不变。正式实现位于项目根目录。这里没有原始 Git 仓库或历史提交，旧材料中的“58 项测试通过”等记录不作为本项目验收依据；本次验证记录见 [docs/VERIFICATION.md](docs/VERIFICATION.md)。

## 在这台 Windows 上启动

已建立 Python 3.12 虚拟环境。双击 `launch_gui.cmd`，也可将 TXT/MD/PDF/Word 或图片拖入启动脚本进入资料生成页；PPTX 和视频分别进入已有转换页与数字人页。PPTX 作为创作资料时，在资料生成页手动添加。命令行运行：

```powershell
.venv\Scripts\python.exe desktop_gui.py
```

窗口按屏幕大小打开。每个页签按“输入与输出”“讲稿与配音”“内容规划”等分组，两项一行；数字人设置只在选择数字人阶段时出现。中间目录、渲染与编码、术语表、背景音乐、片头片尾等不常改的项收在页面底部的“显示更多设置”中，传给命令行的参数不变。指针停在表单任意位置，包括输入框和下拉框上，滚轮都会滚动表单，且不会改动下拉框的选项。设置区按当前页内容取高度，“开始任务”等按钮紧跟在设置区下方，运行日志占用其余全部高度；窗口较矮时只缩短设置区并可滚动，按钮和日志始终可见。“高级参数”默认收起，填写了内容时始终显示。

常用选择会在关闭窗口或开始任务时保存到 `.settings/gui.json`，下次启动自动恢复，包括阶段、讲稿方式、配音后端与音色、语速、并发数、编码、模板、数字人外观、展开状态和窗口大小。输入资料、输出路径、工作目录、片头片尾、背景音乐、术语表、“仅校对备注”、高级参数和密钥不会保存，每次重新填写；失效或不在选项列表中的保存值会被忽略。删除该文件即可恢复默认。

新机器安装：

```powershell
uv venv --python 3.12 .venv
uv pip install --python .venv\Scripts\python.exe -r requirements.txt
```

系统需有 FFmpeg / ffprobe。Windows 上选择 `powerpoint` 渲染时，程序优先调用桌面版 PowerPoint。若 PowerPoint 自动化组件未注册或 pywin32 无法加载，会自动改用可用的 LibreOffice，也支持放在 `.tools/libreoffice/` 下的项目本地副本。其他系统可用 LibreOffice + PyMuPDF。Tkinter 通常随官方 Python 安装；Linux 可能需要系统 `python3-tk`。主程序无需 GPU，只有实际口型模型需要单独的 GPU 环境。

## 先设置本项目的大模型

“PPT 转视频”和“资料生成 PPT / 视频”两个页签共用 **“大模型配置…”**。填写接口、模型、地址和 Key，可选择 Chat Completions / Responses、Token 上限、温度、超时和推理参数，点击“测试连接”实际请求模型生成一小段 JSON，再点击“保存设置”。

默认配置为本项目 `.settings/model.json`。Key 使用当前 Windows 用户的 DPAPI 加密保存，也可填写明确的密钥环境变量名；密码框留空会保留已保存的 Key。这台机器已经把此前授权的配置一次性迁入本项目，后续启动不读取外部项目目录。新机器需在设置窗口完成自己的配置；复制加密配置到其他 Windows 用户后，需要重新填写 Key。

资料的大纲、页面与讲稿，以及已有 PPT 的讲稿增强，都使用这份活动模型配置。`--model-config` 可指定另一份配置，两个 CLI 也支持相同的本次模型覆盖参数。模型创作服务与 TTS 配音服务分别配置。

生成流程已接入 [本地 PPT skill](skills/dv365-ppt-generation/SKILL.md)：按阶段加载大纲、页面和口播规则，固定字数与自适应模式都独立生成 Notes。LandPPT `skills` 目录中现存的文件已完整保留；导入范围及缺失项见 [导入说明](skills/IMPORT.md)。

LandPPT 的 10 个 prompt 源文件完整保存在 [prompt 参考目录](references/landppt-prompts/IMPORT.md)，其大纲、信息设计、模板继承、口播与局部修复规则已适配到上述本地流程。

PPT Master 的完整 skill 与资源包也已导入。其信息关系、视觉层级、视频场景和最终页面口播覆盖规则已接入；导入范围与运行时映射见 [PPT Master 适配说明](references/ppt-master-skills/IMPORT.md)。

## 从资料生成 PPT、详细 Notes 和视频

打开桌面的 **“资料生成 PPT / 视频”** 页面，添加一份或多份资料，选择“生成到哪一步”和“页数模式”。GUI 默认按内容自动决定页数，也可主动指定总页数。“讲稿长度模式”可选指定字数或“按页内容自适应”，让模型基于实际页面和上下文决定讲稿长度，默认每页目标仍为 300 字。CLI / Python API 的旧调用默认保留 10 页。选择“生成视频并添加对口型数字人”并提供人物参考素材，可一次跑完整流程。

默认模板是 `F:\BaiduSyncdisk\自媒体素材\PPT模板\PPT-Template-XHS-CN-v5.pptx`，可更换 PPTX/POTX 或 `clean` / `dark` 内置模板。模板填充与内置模板渲染均由本项目执行，无需安装参考项目。

需要英文成品时，在“生成到哪一步”选择 **“生成可编辑的PPT和详细备注（全英文）”**。该选项使用独立的“英文 PPT 模板”：留空使用内置英文版式，后续可选择英文 PPTX/POTX；原中文模板选择和缓存保留。新增页面文字与 Notes 按全英文生成，自适应正文讲稿通常以 600–1000 个英文词为指导，按内容复杂度详细解释。启用“图文示意图：自动”时，完整的来源框图、时序图等会原样放到相应讲解页，保留图内原有文字（包括中文），并配英文解释和详细口播 Notes；其他资料中已提取、登记的完整来源图片也可复用。模板中标记为品牌 logo／水印的标识也可保留中文原文，正文与 Notes 仍须使用英文；普通正文图片继续接受英文检查。用法与边界见 [全英文 PPT 与 Notes](docs/AUTHORING.md#全英文-ppt-与-notes)。原有中文生成方式不变。

英文模式配合“图文示意图：自动”还支持 Word/PPT 中由原生方框、连线等组成的结构图：在 Windows 上用对应的 Microsoft Word/PowerPoint 将临时副本完整导出为 PDF，再提取原图。PPT 隐藏页和原始 Notes 会保留；源文件只读。首次转换时对应 Office 应用须未运行，程序不会接管用户已打开的实例。旧 Office 段落型大纲需重新生成，中文流程仍使用原来的读取方式。

“图文示意图”默认自动：根据资料生成可编辑的架构图、流程图、交互顺序图和对比图，也可复用资料中的位图；PDF 中完整的框图、时序图、字节布局图等结构图会被原样裁剪到新 PPT（逐步展开的动画页自动合并，排除来源页脚 Logo、页码和正文残留项目符号，去掉激光笔红点，保留图内文字、数据和连线），由视觉模型读图后配中文讲解要点和详细口播 Notes（详见 [docs/AUTHORING.md](docs/AUTHORING.md) “PDF 结构图”）。选择数字人阶段后，参考素材、位置、宽度比例和形状可直接调整。任务成功会显示中文总结和结果窗口，可打开实际生成的 PPT、视频或讲稿；失败、取消分别提示。

PDF 若包含演示编辑器的工具栏、左侧缩略图或灰色工作区，会先定位幻灯片画布，再仅裁取必要的技术图与标注；页脚 Logo、页码和图外段落不进入截图。生成的页面与备注直接讲解内容，不使用“资料”“原图”“原资料”“原文”或“第xx页”等来源化表述与页码引用。

“总页数”下方的 **讲解细度按钮** 默认“详细教学”，也可选择“简洁概览”。自动详细教学先识别讲解单元，再检查独立页面覆盖，避免把多步骤、案例和定位任务全部压进一页；适用于全部支持的输入材料；文件资料的自动详细教学没有固定 100 页上限，长资料按小批量持续累积页面。指定总页数仍优先，自动页数没有固定 24 页要求。

```powershell
# 自动页数、讲稿和图示；输出按大纲标题命名
.venv\Scripts\python.exe materials2video.py "资料\课程说明.md" --stage ppt --slides auto --notes-words auto --visuals auto

# 全英文可编辑 PPT 和详细 Notes，使用内置英文版式
.venv\Scripts\python.exe materials2video.py "资料\课程说明.md" --stage ppt --english-only --slides auto --notes-words auto --template clean

# 总页数和每页讲稿长度均自适应，生成模板 PPT 和 Notes
.venv\Scripts\python.exe materials2video.py "资料\课程说明.md" -o outputs\course.pptx --stage ppt --slides auto --notes-words auto

# 先生成大纲，校对输出目录里的 outline.json
.venv\Scripts\python.exe materials2video.py "资料\课程说明.md" "资料\参考.pdf" -o outputs\course.pptx --stage outline --slides 10

# 使用编辑后的大纲生成模板 PPT 和详细 Notes
.venv\Scripts\python.exe materials2video.py "资料\课程说明.md" "资料\参考.pdf" -o outputs\course.pptx --stage ppt --outline outputs\course_authoring\outline.json

# 直接完整生成配音视频，再按每页音频生成对口型数字人
.venv\Scripts\python.exe materials2video.py "资料\课程说明.md" -o outputs\course.pptx --stage avatar --avatar-ref "F:\BaiduSyncdisk\自媒体素材\我的照片.jpg"
```

支持 `.txt/.md/.pdf/.docx/.doc/.word/.pptx/.potx`，以及 `.jpg/.jpeg/.png/.bmp/.webp/.gif/.tif/.tiff` 图片，提取来源页码、表格文本、已有 PPT Notes 或图中文字。图片与扫描 PDF 默认本地 OCR，本机已配置英文与简体中文语言包；识别的术语、数字及图中关系需校对。原图保留为 PPT 素材，多页 TIFF 逐页保留，GIF 作为静态资料使用首帧并提示。没有可读文字的图片需补充图注或配套文字说明。位图也可来自 Markdown 本地引用和 Word/PPT/PDF 嵌入图片。旧版 `.doc` 需要本机 Microsoft Word。大纲按“首块结构分析 → 初始大纲 → 逐块更新完整大纲”生成，JSON 修复耗尽后调用备用错误恢复，失败块可断点继续；图示关系依据资料生成，不编造照片、周期数或测量值。

输出 PPTX 留空时，默认生成 `outputs/<大纲标题>.pptx/.mp4`，同名的新任务加 ` (2)`、` (3)` 编号；有效缓存的同一任务继续复用已分配名字。默认资料工作目录为 `outputs/.authoring/jobs/<首份资料名-路径散列>/`，其中 `result.json` 返回真实产物路径。显式 `-o` 保留指定名字；若已有文件不属于本任务，则为 PPT 自动编号，自定义视频路径冲突会报错。`--build` 指定资料工作目录，`--video-build` 指定视频音频和时间轴目录。详细参数、图示来源、缓存和 Python API 见 [docs/AUTHORING.md](docs/AUTHORING.md)。

此前基础流程已完成资料到数字人的实际联测：3 页、283.16 秒。[PPT](outputs/materials_flow/reset_course.pptx) · [配音视频](outputs/materials_flow/reset_course.mp4) · [对口型数字人视频](outputs/materials_flow/reset_course_avatar.mp4)。本轮功能的实际验收记录见 [docs/VERIFICATION.md](docs/VERIFICATION.md)。

## PDF 如何生成 PPT 与详细 Notes

PDF 先由本项目在本地使用 PyMuPDF 读取，再按配置调用大模型完成大纲、页面内容和讲稿，最后沿用上文的默认 PPT 模板或用户指定模板导出。**没有调用 PPT Master 自带的 PDF 转 Markdown 工具**；PPT Master 的可选导出桥接只参与下游 SVG、质量检查和 PPTX 导出，默认模板流程不依赖其外部源码目录。

```text
PDF → 本地提取文字 / 扫描页 OCR → 带来源 ID 和页码的资料片段
    → 收集嵌入图片 / 裁剪完整结构图 → 四步视觉读图
    → 分块生成大纲并检查资料覆盖 → 生成有引用的页面内容与中文讲解
    → 独立生成逐页详细 Notes → 排版、字体、备注及 PPTX 结构检查
    → 导出 PPTX → 可选配音、字幕、视频与数字人
```

结构图提取、读图和图示规划由“图文示意图：自动”（`--visuals auto`，默认值）启用；关闭后仍执行文字/OCR、大纲、正文、Notes 和模板导出流程。

### 1. 读取 PDF：文字优先，扫描页本地 OCR

- 打开时检查文件；损坏或加密的 PDF 会明确报错，需先修复或解密。可编辑文字按阅读顺序提取，并保留“第 N 页”的定位；空白页会提示，不会虚构内容。
- 页面没有文字但含图片或矢量绘图，或者有图片占页面面积 **45% 以上且文字少于 80 个字符**时，判定需要 OCR。这也覆盖只带页码、页脚等少量可检索文字的扫描页。
- GUI 的“图片 / 扫描 PDF 自动 OCR”和资料 CLI 默认开启。PDF OCR 使用 PyMuPDF 内置的 Tesseract 接口，以 **200 DPI、中英文 `chi_sim+eng`** 识别；语言包可通过 `--tessdata`、`TESSDATA_PREFIX` 或项目 `.tools\tessdata` 配置，无需另外安装 `tesseract.exe`。
- OCR 失败、未识别到文字，或使用 `--no-ocr` 后遇到必须识别的扫描页，当前默认资料流水线会报错，避免跳过资料继续生成。成功识别也会标明页码，提醒校对术语、数字和表格。

实现见 [PDF 读取与资料分段](authoring/sources.py)。

### 2. 完整分段并保留来源，而不是只截取前半部分

文字按段落、换行或句号等自然边界切分，每段上限为 `min(6000, max_source_chars // 2)` 字符，并保留稳定的来源 ID、页码及片段定位。同一输入的分段可追溯，分段本身不丢弃原文。

`--max-source-chars` 默认 60000，是正文与讲稿的模型资料上下文预算，不是文件截断上限。内容超过预算时分层摘要，全部相关片段都参与处理；摘要仍可能压缩细节，需在大纲和 Notes 中检查重点是否保留。后续页面通过来源 ID 引用依据，引用另作备注注释，不混入口播正文。

### 3. 收集图片，提取完整框图、时序图等结构图

启用自动图示时，PDF 同时走两条素材路径：

- **嵌入位图复用**：提取 PDF 的嵌入图片，处理透明效果，统一保存为 PNG，按 SHA256 去重，并关联来源页及正文。初始图注最多取页面文字前 240 个字符；模型只能选择已登记的素材 ID，不能自行填写任意本机路径或网络地址。没有可关联文字、无法解码、超过 2500 万像素或 32 MB 等素材会提示。
- **完整结构图裁剪**：将 PDF 页面渲染为图像后，定位框图、时序图、流程图、状态机、字节/数据布局图和表格等。因此不局限于嵌入位图，**PDF 中的矢量结构图也可渲染后裁剪保留外观**。

结构图处理方式：

1. **合并逐步展开页**：如果前一页的可见内容几乎都保留在后续页中，则视为同一页动画的中间帧，只读取最后完整的一帧，减少重复 OCR 和讲解。例如已验证的示例 PDF，第 1–12 页合并后使用第 12 页；这不是固定页码规则，其他资料按实际画面判断，日志会提示合并结果。
2. **按几何关系找完整图**：方框、填充格、线条、连接线与相邻短标签聚成一组；上下或左右排列的相关子例合并，尽量保留表头、位号、行标签、参数说明和气泡注释。标题、整行正文及折行不作为结构图的一部分，裁剪框中混入的正文会清理。
3. **保守清理干扰**：对符合特征的小型激光笔红点做清理，保护红色文字和有意义的图例；整页上下文图和裁剪图同步处理，避免模型把光标当作标记。整页截图不再作为普通图片素材重复插入。
4. **保留原图而不是重新绘制**：结构图作为图片放入 PPT，保留原有文字、颜色和连线关系；不会自动重建成可逐个编辑的方框、连线或原生表格。依据文字另行生成的架构图、流程图等仍可使用原生可编辑对象。

素材管理与图形检测见 [图片素材登记](authoring/assets.py)、[PDF 结构图提取](authoring/figures.py)。

### 4. 四步视觉读图，先转写事实再解释

当前配置的页面生成模型需要支持图片输入。读图不再仅凭一张缩小的整图直接编写讲解，而是按以下步骤处理：

| 步骤 | 处理方式 |
|---|---|
| 判断与完整性检查 | 同时提供整页图和裁剪图，判断是否为结构图、图的类型和裁剪是否完整，并转写页面正文。模型提出扩大范围时，只有对应区域存在程序检测到的其他图形才合并，不盲目把标题和正文拉回图里。 |
| 分块放大转写 | 按空白间隔拆成最多 4 个局部，放大后逐格、逐框记录文字、数值、分组、列位置和颜色，白色/空白格也明确记录，减少浅色填充和相邻列被看错的问题。 |
| 依据文字解读 | 不再看图，只依据转写事实和页面正文，按定义核对计算，生成中文图题、图注和逐步读图说明；不凭印象补写图中没有给出的中间值。 |
| 再次核对与修正 | 将草稿中的数值、颜色、空白格、位置、分组和计算与转写逐句比对，修正矛盾，日志提示修正情况。 |

结果保存在任务目录的 `figure_readings` 中；图片、页面文字、模型配置或读图规则等相关输入未变时可复用。读图说明形成独立来源片段，例如“第 12 页 · 结构图 1”，供大纲、正文和讲稿引用；逐项转写和核对事实也会提供给相关页面生成步骤。

**四步处理不能保证模型事实完全正确。** 若模型不支持图片输入或读图调用失败，会明确提示，保留图片与原页的关联，讲解以可用页面文字为准，不能把这种回退当成已完成视觉核验。实现见 [结构图读图与页面分配](authoring/figure_reading.py)。

### 5. 生成大纲和教学页面，检查资料与图示覆盖

- 大纲按“首块结构分析 → 初始大纲 → 逐块更新完整大纲”生成。`--analysis-depth fast|normal|deep` 的块上限分别为 1500 / 3000 / 4000 字符，默认 normal，长来源段内重叠 200 字符。
- “详细教学”先建立讲解单元清单，再检查来源与独立页面覆盖，避免把定义、步骤、案例和易错点全部挤在一页。每块完成后保存进度，失败可断点继续；输出 `outline.json` 和 `outline.md`，可以人工校对后用 `--outline` 继续。
- 正文只使用本页引用的资料与合法素材，检查图片和文字的同源关系；需要时根据有依据的关系生成可编辑架构图、流程图、交互顺序图或对比图，不编造周期数、测量值等事实。
- 凡是依据某张结构图讲解的内容页都绑定该原图；**自动页数模式**会为尚未被任何页讲到的结构图补页。详细教学时，同一张图可能在连续多页重复出现，这是为了分步讲解时让原图一直在画面上，不是重复提取错误。指定总页数仍优先，需要自行确认覆盖是否充分。
- 原图页配 2–4 条中文读图要点；通常左图右文，宽图采用上图下文，选择让图片显示更大的布局。图片等比完整放入、不拉伸、不二次裁掉内容，图注紧贴下方。
- 页面按实际导出区域和字体测量检查版面；放不下时携带错误信息重新生成，未通过的草稿保存在任务目录的 `rejected` 中供定位。

### 6. 独立生成通俗、详细、适合口播的 Notes

Notes 独立调用讲稿生成步骤，以本页实际内容、引用资料和结构图事实为依据，而不是简单复制 PPT 要点。图页按照“这张图解决什么问题 → 按什么顺序读 → 逐部分解释 → 生活化类比 → 易错点 → 一句话结论”展开，解释图中的数值、颜色与关系；事实和数字需要来源支持。

使用 `--notes-words auto` 时按页面内容自适应，结构图讲稿通常以 700–1500 字为目标，也可能更长，**不是所有页面的固定字数承诺**。也可明确指定目标字数。来源 ID 不会作为口播朗读，原有 Notes 写入、保留及后续人工编辑流程继续适用；生成后可在结果窗口“编辑逐页备注…”校对，再继续配音出片。

### 7. 模板导出、校验与缓存

- 提供 PPTX/POTX 时填充所选模板；内置主题默认使用本地渲染器。只有显式使用可选 PPT Master 导出桥接的内置主题路径，才执行 SVG、质量检查及 PPTX 导出，并将原 Notes 写回，避免下游转换改写讲稿。
- 最终检查页数、Notes、字体和 PPTX 结构，通过后才发布输出，失败不以不完整结果替换已有成品。
- 输入资料、模板、模型或生成参数变化会使相关生成缓存失效；未变化的阶段按缓存规则复用，不需每次从头请求模型。

### 使用方式与能力边界

GUI 中选择“资料生成 PPT / 视频”，添加 PDF，沿用默认模板，设置“图文示意图：自动”“页数模式：自动”“讲解细度：详细教学”“讲稿长度模式：按页内容自适应”，并在“大模型配置…”中使用支持图片输入的模型。命令行示例：

```powershell
# PDF 原图 + 中文讲解 + 详细口播 Notes，使用默认模板
.venv\Scripts\python.exe materials2video.py "资料\课程.pdf" --stage ppt --slides auto --outline-detail detailed --notes-words auto --visuals auto

# 关闭原图提取和自动图示，只使用文字 / OCR 流程
.venv\Scripts\python.exe materials2video.py "资料\课程.pdf" --stage ppt --slides auto --notes-words auto --visuals off
```

使用时仍需注意：

- **普通文字页中的每张图片不会自动单独 OCR**；被检测为结构图的区域走上述视觉读图流程，但未识别的截图、照片或图中小字不保证进入资料依据。必要时补充图注、可检索文字，或单独导入相关图片。
- **表格的文字提取不等于保留表格结构**：行列可能被展平；结构图裁剪可保留表格外观，但不生成原生可编辑表格。复杂排版、手写字、公式和模糊扫描均需人工核对。
- **图形定位和动画合并是自动检测，不是任意 PDF 的完整性保证**。复杂背景、跨页结构图和特殊布局可能需要人工检查裁剪边界、短标签和页面合并结果。
- **视觉模型仍可能看错浅色填充、位号、列位置和数字**。放大转写与逐句核对用于降低错误，不能替代人工审阅；更强的视觉模型可能改善效果，关键技术结论、计算和口播稿应在出片前校对。
- `--visuals off` 不会关闭扫描页所需的 OCR；`--no-ocr` 也不是把扫描页直接交给视觉模型的开关，当前默认资料流水线遇到扫描页会明确报错。

更多参数、分阶段生成、Python API 和图示规则见 [资料创作说明](docs/AUTHORING.md)。

## 先校对，再出片

“PPT 转视频”页签默认 **“模型生成/完善讲稿”**，按页面文字、表格、图表数据和原 Notes 调用模型生成讲稿，随后配音。可改为“仅补缺失讲稿”或“保留原 Notes”。增强写入 build 内的独立 PPTX 副本，保留页面、媒体与控制标记；已有人工稿选择“保留原 Notes”。

在 **“PPT 转视频”** 页的 **“输入与输出”** 下勾选 **“数字人对口型”**，然后选择一张清晰的正面照片或一段人物视频。小窗默认显示在右下角，形状为圆形，宽度占画面的 22%，可按需调整。任务会保留配音视频，并用本机 MuseTalk 按每页配音同步口型，另存为 `<视频名>_avatar.mp4`。

该选项与 **“生成到哪一步”** 联动，初次使用默认关闭。取消勾选即可只生成配音视频。选择 **“仅校对备注”** 时暂时停用对口型，无需提供人物素材。

**调整数字人大小和位置**　在“PPT 转视频”“数字人画中画”和“资料生成 PPT / 视频”三个页面都可以拖动宽度滑块，或直接填写比例（例如 `0.16` 表示视频宽度的 16%）。点击 **“预览并拖动位置…”**，可以选择九宫格位置，也可以直接在画面中拖动头像。点击“应用”后生效，取消会保留原设置。已有渲染页面或带时间轴的成片可以翻页检查遮挡。没有预览素材时会显示布局示意图。

**避免挡住文案**　选“右上角”时，小窗紧贴画面顶部和右侧，其他八个预设仍保留画面宽度 3% 的边距。拖动小窗可自由留白或贴边，预览会显示离最近两条边的距离。文案密集时，可先把宽度调到 13% 再翻页检查。

已有成片只想调整小窗时，在“数字人画中画”页选择**不带数字人的配音视频**、原来的 `_build` 目录和相同参考素材。保留缓存且不启用 `--force` 时，MuseTalk 可以复用逐页口型片段，只重新缩放并叠加。要保留上一版，请另选输出文件名。完成后结果窗口优先显示数字人成片。

命令行的 `--avatar-pos`（独立画中画命令为 `--pos`）支持九宫格 `tl tc tr`、`ml mc mr`、`bl bc br`，也可用 `75,20` 指定横向和纵向百分比。自由定位的百分比按画面扣除小窗尺寸后的可移动范围计算，`0,0` 为左上角，`100,0` 为右上角。独立画中画命令可用 `--margin 0.03` 为所有位置指定 3% 边距，百分比在边距内计算。备注中的逐页位置或关闭标记仍然优先。

CLI / Python API 为兼容旧调用，默认 `notes_mode=keep`。显式使用 `--notes-mode enhance` 才增强讲稿，`--notes-mode missing` 仅补空白；`--notes-words auto` 按页内容自适应，也可指定 60–3000。使用模型增强的 `--dry-run` 仍会调用模型生成讲稿，但不会调用 TTS。

```powershell
.venv\Scripts\python.exe ppt2video.py examples\sample.pptx --dry-run
.venv\Scripts\python.exe ppt2video.py examples\sample.pptx --notes-mode enhance --notes-words auto --render powerpoint --subtitles
.venv\Scripts\python.exe ppt2video.py deck.pptx --stage avatar --notes-mode enhance --render powerpoint --avatar-ref "F:\BaiduSyncdisk\自媒体素材\我的照片.jpg" --avatar-pos br --avatar-size 0.22 --avatar-shape circle
.venv\Scripts\python.exe ppt2video.py examples\sample.pptx --render powerpoint --subtitles --tts-workers 2
.venv\Scripts\python.exe ppt2video.py --list-voices
```

输出 `<deck>.mp4`、`<deck>.srt`、`<deck>.chapters.txt`；`<deck>_build/` 保留校对表、页面图、分步图、每页 WAV、TTS 缓存、`timeline.json`、`chapters.json`、`chapters.ffmetadata`、`covers.json` 和封面候选帧。MP4 内也写入章节。用 `--build`、`--output` 自定义位置；数字人脚本需要同一份 build，可用 `--build` 显式指定。

PPT 入口的 `--stage video|avatar` 默认 `video`。`--output` 始终指定配音视频，数字人另存为 `<视频名>_avatar.mp4`，可用 `--avatar-output` 指定。数字人阶段成功后，结果列出本次 PPT、配音视频和数字人视频；数字人失败时保留主视频、WAV 和 `build/avatar.log`，重跑可复用逐页配音与口型缓存。勾选“仅校对备注”或使用 `--dry-run` 时只校对，无需人物素材，也不会启动数字人。

资料生成到 PPT 后，可在结果窗口点 **“编辑逐页备注…”**，逐页校对并保存到当前 PPT 或另存。点 **“保存并继续生成视频”** 会载入已保存的 PPT、切换到“PPT 转视频”、设置 `keep` 并清空旧的输出和 build 字段，按当前 PPT 重新确定位置，人工讲稿不会被模型重写。在“PPT 转视频”页编辑后继续，会保留该页已选的配音视频或数字人阶段；也可直接从此页打开备注编辑器。

## 备注控制

| 写法 | 行为 |
|---|---|
| `# 注释` | 整行不朗读 |
| `[skip]` | 整页跳过 |
| `[dur=6]` | 本页至少 6 秒，口播更长时不会截断 |
| `[pause=1.2]` | 插入 1.2 秒静音，包括明确写在首尾的停顿 |
| `[next]` | 页面进入下一步，空步骤按 `--step-min-dur` 停留 |
| `[avatar=off]` | 关闭本页数字人 |
| `[avatar=tl/tr/bl/br]` | 数字人位置；实际写单个值，如 `[avatar=bl]` |

隐藏页默认跳过。分步显示依次取自形状名/替代文字的 `[step=k]`、PPT 单击进入/退出动画、正文段落。第 0 步为初始页面；最后一步显示完整原页。`--ignore-next` 可快速预览。分步重现离散显示状态，不保留动画运动、切换或嵌入视频。

## 配音与术语

全局文件为 [config/pronunciation.json](config/pronunciation.json)。两个生成页顶部的“配音读法规则…”按钮打开同一文件；每个口播段生成音频前重新读取，保存修改后下一段自动生效，缓存按实际配音文本选择。默认 `0x1000` 读“十六进制 一 零 零 零”，`IOMMU`、`AXI` 等缩写逐字母读；PPT、Notes、字幕保留原文。新增词写进 `terms`，通用文字替换或逐字符规则写进 `regex_rules`，预定格式和可复制示例见 [docs/PRONUNCIATION.md](docs/PRONUNCIATION.md)。

| 后端 | 用法 | 字幕对齐 |
|---|---|---|
| `edge` | 默认，无 API key，音色 `zh-CN-YunxiNeural` | 逐词时间戳 |
| `local` | 使用项目根目录的 `My-AI-Voice.MP3` 和本地 Qwen3-TTS 模型，按讲稿生成新语音 | 按实测分段时长，段内按字数估算 |
| `openai` | `--tts-url`、`--tts-model`、`--voice`；兼容 `/audio/speech` | 字数比例 |
| `cmd` | `--tts-cmd @command.txt --tts-ext wav` | 字数比例 |
| `azure` | 官方 Speech REST，支持 SSML phoneme | 字数比例 |

OpenAI 兼容服务密钥优先通过 `TTS_API_KEY` / `OPENAI_API_KEY` 环境变量传入；Azure 使用 `AZURE_SPEECH_KEY`、`AZURE_SPEECH_REGION`。默认 OpenAI URL 是云端接口；连接本地模型时明确指定本地 URL。GUI 的高级参数可传所有 CLI 参数；不要把密钥写入任务文件。

两个生成页的音色下拉框按当前 TTS 后端分别提供选项：Edge / Azure 有常用中文男女声、方言和英语，OpenAI 使用对应音色名，`cmd` 可填写自定义 ID。切换后端会调整列表；Edge 的“刷新音色”异步获取在线目录，失败时保留已有列表。Azure 可用音色以所用服务区域为准。本项目保存的大模型 Key 不会自动用于 TTS。

**使用自己的音色**　在任一生成页的 `edge` 音色列表顶部选择 **My-AI-Voice.MP3 · 本地音色克隆**，后端会自动切到 `local`。切回 `edge` 即可选择在线音色。命令行可用 `--tts local`。更换同名录音会自动使用新的音频缓存。若有与录音匹配的文字稿，可存放在 `.settings/voices/<录音文件的 SHA256 小写值>.txt`，编码为 UTF-8。没有文字稿时直接提取音色。

**本地配音加速**　程序先检查缓存，只在缺少配音时加载一次模型。相邻页面的讲稿片段会在同一块 NVIDIA GPU 上分批合成，按原顺序写回各段音频和时间戳。程序根据可用显存自动选择每批 1–16 段，显存不足时减半重试，无需调整 `--tts-workers`。使用下方版本和模型默认采样参数时会尝试启用 CUDA Graph，无法启用时自动沿用常规推理。运行日志会显示实际批次和配音总耗时。

新机器需要单独安装本地配音依赖。以下示例适用于 Windows、Python 3.12 和支持 CUDA 12.8 的 NVIDIA 驱动。在项目根目录执行以下命令，将 [Qwen3-TTS-12Hz-0.6B-Base](https://huggingface.co/Qwen/Qwen3-TTS-12Hz-0.6B-Base) 下载到项目的 `.tools` 目录。

```powershell
.venv\Scripts\python.exe -m pip install torch==2.7.1 torchaudio==2.7.1 --index-url https://download.pytorch.org/whl/cu128
.venv\Scripts\python.exe -m pip install qwen-tts==0.1.1 "numpy<2.3"
.venv\Scripts\hf.exe download Qwen/Qwen3-TTS-12Hz-0.6B-Base --local-dir .tools/Qwen3-TTS-12Hz-0.6B-Base
```

两个生成页的 **“播放语速”** 可选 **“标准语速（1.0 倍）”**（默认）和 **“快速播放（1.1 倍）”**。快速模式对配音统一变速并保留音高，支持全部 TTS 后端；字幕、页面分步和数字人使用调整后的音频与时间轴。从资料页编辑备注后继续生成视频会保留选择。命令行两个入口均可传 `--speech-speed 1.1`，改回 `1.0` 恢复标准。显式停顿、首尾留白、无口播页、片头片尾和背景音乐保持原节奏，`[dur=N]` 仍表示本页最低时长。高级 `--rate` 继续控制 TTS 合成语速，播放倍速在该合成结果上生效。

命令模板支持 `{text}`、`{text_file}`、`{out}`、`{voice}`，先分词再替换，支持 Windows 反斜杠及 UTF-8 BOM 文件。命令直接执行，不经过 shell，不支持管道或 shell 重定向。

```powershell
.venv\Scripts\python.exe ppt2video.py deck.pptx --render powerpoint --tts openai --tts-url http://127.0.0.1:8000/v1 --tts-model cosyvoice --voice speaker1
.venv\Scripts\python.exe ppt2video.py deck.pptx --render powerpoint --tts azure --voice zh-CN-XiaoxiaoNeural --pron-map terms.phoneme.example.json
```

`--pron-map terms.example.json` 追加本次读法并覆盖同名全局术语；`--no-default-pron` 显式关闭全局通用规则及内置术语。对象格式可写 `{"重庆":{"phoneme":"ch ong 2 q ing 4","alphabet":"sapi","text":"重庆"}}`。Azure 使用音素；其他后端使用 `text` 回退。音素必须符合音色支持的语言和字母表，见 [Azure 官方发音说明](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/speech-synthesis-markup-pronunciation)。

`--tts-workers N` 并行处理各页，edge 最多 2；每段缓存包含后端、音色、参数和文本签名。`--force` 强制重配，PPT 数字人阶段也会重建口型片段缓存。`--dry-run` 仅校对，不访问配音服务。

针对 [edge-tts #490](https://github.com/rany2/edge-tts/issues/490) 的旧合成地址 403，程序在客户端仍使用 `speech.platform.bing.com/consumer/speech/synthesize/readaloud/edge/v1` 时自动切换到微软新合成地址 `api.msedgeservices.com/tts/cognitiveservices/websocket/v1`，保持晓晓等音色、原认证算法、语速和逐词时间戳不变，不修改安装的第三方包。上游已经使用其他地址时不覆盖；这是旧版客户端的临时兼容，官方修复后可删除。旧音频缓存继续复用。新地址仍返回 403 时停止本轮重复请求及后续排队页面的网络调用，并保留 PPT、讲稿与有效音频缓存。音色列表能刷新并不证明实际配音可用；不会静默更换音色。再次开始任务会重新尝试连接，或可显式选择其他已配置的 TTS 后端。

## 片头、竖屏与章节

```powershell
.venv\Scripts\python.exe ppt2video.py deck.pptx --render powerpoint --intro intro.mp4 --outro outro.mp4 --bgm music.mp3 --subtitles
.venv\Scripts\python.exe ppt2video.py deck.pptx --render powerpoint --preset-vertical --subtitles
```

片头片尾统一尺寸、帧率和音频格式；无音轨时补静音。字幕、分步、章节和数字人时间轴随片头整体偏移，片头片尾默认关闭数字人。BGM 混入 PPT 正文，片头片尾保留各自音频。

竖屏为 1080×1920，幻灯片等比缩放置于上方、字幕位于中部，下方留空。字幕默认 `--sub-size 10 --sub-max-len 14`，横屏默认 `16/22`，显式参数优先。正文章节以页面标题命名，片头片尾也各自生成章节；候选封面只抽取正文每页最后一步。上传平台的章节数量和最小时长要求仍需根据实际视频调整；短测试稿可能不符合平台自动章节规则。

## 视频编码与 CPU 占用

三个页签均可选择“视频编码”和“视频 CPU 线程”。默认 `auto` 会实际试编码一帧，NVENC 可用时用 NVIDIA GPU 编码，失败后最多改用 CPU 重试一次；选 `nvenc` 则失败即报错，选 `cpu` 使用软件编码。资料入口会把同一设置传给主视频和数字人阶段。

`--cpu-threads` 默认 4，支持 1–32，分别限制 FFmpeg 的解码、滤镜和 CPU 编码线程；不是整个程序总共只有 4 个线程。视频编码选择也不会关闭 MuseTalk 的 CUDA 推理。

```powershell
.venv\Scripts\python.exe ppt2video.py deck.pptx --render powerpoint --video-encoder auto --cpu-threads 4
.venv\Scripts\python.exe materials2video.py lesson.md --stage avatar --avatar-ref portrait.jpg --video-encoder auto --cpu-threads 4
.venv\Scripts\python.exe avatar_pip.py deck.mp4 --driver musetalk --ref portrait.jpg --video-encoder cpu --cpu-threads 4
```

仅静态 PPT 主编码在 `preset=medium` 时，为 NVENC 使用较快的 `p1`，CPU 路径仍为 `medium`；显式 `--preset p4` 等 `p1–p7` 可锁定 GPU 预置，片头片尾和动态素材按原映射处理。本机两轮样本中，静态 PPT 的 GPU 编码与原全核 CPU 耗时接近（2.176 秒 / 2.127 秒），CPU 核秒降低约 94.2%；数字人短片归一化虽然降低 CPU 开销，墙钟耗时略长。这些结果不代表整片必然更快，详细取舍与质量抽样见 [性能记录](docs/PERFORMANCE.md)。

## 数字人后处理

桌面界面的“数字人画中画”现在默认选择 **对口型（MuseTalk）**。选择 PPT 成片、原 build 中间文件目录和人物参考照片/视频，点击“开始任务”即可逐页用配音生成口型。模型使用本项目已安装的 `.gpu-lab` 环境，无需手写命令。

这里的同步是“先生成口型，再输出与 PPT 配音同步的视频”；首次生成需要等待，后续未修改的页面复用缓存。`static` 仅做静态/待机叠加。

```powershell
.venv\Scripts\python.exe avatar_pip.py deck.mp4 --driver musetalk --ref me.mp4
.venv\Scripts\python.exe avatar_pip.py deck.mp4 --driver static --ref me.png --shape circle --pos br --size 0.22
.venv\Scripts\python.exe avatar_pip.py deck.mp4 --driver video --avatar-video full.mp4 --chroma 0x00FF00:0.12:0.08
.venv\Scripts\python.exe avatar_pip.py deck.mp4 --driver cmd --ref me.mp4 --driver-cwd F:\models\MuseTalk --driver-cmd "@driver_cmd.txt"
```

`musetalk` 自动调用本机模型逐页对口型；`static` 为照片/循环视频，不做口型；`video` 使用已有完整视频；`cmd` 接入其他口型驱动。支持圆形/圆角/矩形、描边、绿幕、`--idle` 待机片段和缓存。片段按内容与完整生成参数缓存，换位用半开时间区间防止边界重叠。命令行未指定驱动时仍保留 `static` 默认值，以兼容已有调用。

模型装在其他位置时使用 `--musetalk-root` 和 `--musetalk-python`；`--musetalk-work-dir` 指定无空格的 ASCII 临时目录。环境缺失会明确报错，不会退回静态模式。未用默认输出名时，记得传入正确的 `--build`，口型使用该目录中每页的 WAV，合成保留原视频音轨。

对口型会按空闲显存自动选择批量 8/16/32，使用相同照片时复用遮罩，并直接编码生成帧，避免大量 PNG 写入。可用 `--musetalk-batch-size 16` 手动指定批量。CUDA 推理、视频编码与 CPU 预处理是不同阶段，利用率会随阶段变化。性能实测见 [docs/PERFORMANCE.md](docs/PERFORMANCE.md)。

VAE 的像素量化与 RGB/BGR 转换已移到 CUDA，经过逐像素一致性检查后只回传 uint8 帧。10.82 倍改善是这一小段后处理的基准值，不是整片速度。CPU/测试替身仍走原实现，原模型源码不变。口型缓存包含加速实现哈希，因此升级后会按新签名重建一次片段；旧缓存没有删除，同版本后续运行仍可复用。

同一任务默认常驻并复用模型和人物素材，GPU 生成下一批帧时并行合成上一批。任务完成会释放推理进程；只有确实需要逐页独立进程时添加 `--musetalk-single-shot`。重新启动界面后的新任务会启用完整更新。

MuseTalk、LatentSync、Duix 接线见 [drivers/README.md](drivers/README.md)。本机 GPU 安装与验证见 [gpu_verify/README.md](gpu_verify/README.md)。GPU 模型的许可证、权重和服务配置属于各自项目；静态小窗测试不能代替模型口型质量验收。

本机 MuseTalk 环境已安装并实跑通过，可直接使用内置驱动：

```powershell
.venv\Scripts\python.exe avatar_pip.py examples\sample_verified.mp4 --build .verification\real_build --driver musetalk --ref .gpu-lab\MuseTalk\data\video\yongen.mp4
```

已生成的 3 秒中文实际口型示例是 `examples/chinese_gpu_avatar_verified.mp4`；[GPU 验收摘要](gpu_verify/reports/2026-10-07-summary.md) 包含具体依赖、兼容调整与完整日志。

## 开发参考与可选接入

资料创作提示词与模型协议参考 LandPPT，原生图文规划与 PPT 导出参考 PPT Master；相关来源和许可证说明见 [docs/AUTHORING.md](docs/AUTHORING.md#开发参考与许可证)。正常使用本项目的模型设置、模板生成、Notes 编辑与出片，无需这两个参考项目的目录或服务。

如需复用已有 PPT Master 成品，可选用“导入 PPT Master”，选择含 `exports/` 的项目。多个导出会要求选择具体文件，原项目不会被改写。这是独立的可选桥接能力；命令行和 Python API 见 [docs/INTEGRATION.md](docs/INTEGRATION.md)。

```python
from any2video_adapter import convert_pptx
result = convert_pptx("deck.pptx", render="powerpoint", subtitles=True, tts_workers=2)
print(result["output"])
```

```powershell
.venv\Scripts\python.exe any2video_adapter.py examples\job.example.json --result result.json
```

## 测试与限制

```powershell
.venv\Scripts\python.exe -m unittest discover -s tests -t . -v
```

测试包含 XML/备注解析、时长规划、缓存、命令解析和真实 FFmpeg 端到端测试。离线配音使用明确标记的测试音，不伪装为真实 TTS；真实 PowerPoint、edge 和 GPU 验证另列于报告。详见 [docs/TESTING.md](docs/TESTING.md)。

LibreOffice 与 PowerPoint 的字体/排版可能有差异；缺字体需补齐。云 TTS 依赖网络。Azure、OpenAI 兼容服务、LatentSync 与 Duix 的真实调用需提供对应凭证或已安装服务。本项目不会自动发布视频。
