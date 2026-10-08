# LandPPT prompt 原文与本地适配映射

来源：`F:\try\LandPPT\src\landppt\services\prompts`；导入日期：2026-10-07。

本目录完整保存源目录现存的 10 个 Python 源文件，共 125,195 字节，排除 `__pycache__`。文件内容保持原字节；[manifest.json](manifest.json) 记录每个文件的相对路径、源路径、字节数与 SHA-256。导入不执行或导入这些模块，也不连接 LandPPT 服务。

原文中的 `system_prompts.py` 引用了同目录 `prompts.md`，但该资源在源目录中实际不存在。上游加载函数在缺失时使用默认 HTML 提示词；本次如实记录缺失，不补造同名文件。

## 完整覆盖映射

下表是原文到本地运行时规则的映射，不表示直接执行每个上游方法。模型接收本地适配后的阶段指导，输出仍须符合当前任务的 JSON schema、资料来源、模板容量和页数设置。

| 上游文件与关键入口 | 迁移的语义规则 | 本地适配与运行时入口 |
|---|---|---|
| [outline_prompts.py](outline_prompts.py)：`get_outline_prompt_zh/en`、`get_streaming_outline_prompt`、`get_outline_generation_context` | 一页一项核心任务；要点对应可表达的信息关系；首尾、目录、过渡与内容页各司其职；页数与语言遵循任务；明确来源日期优先 | [outline.md](../../skills/dv365-ppt-generation/references/outline.md) → [authoring/prompts.py](../../authoring/prompts.py) 的大纲提示；保持本地 `index/layout/source_refs/visual_kind/visual_goal` 字段 |
| [content_prompts.py](content_prompts.py)：`get_slide_content_prompt_zh/en`、`get_enhancement_prompt_zh/en`、阶段与子任务背景 | 表达简练、层级清楚、面向受众和场景；压缩与改写保留有效事实；当前调用只完成当前阶段 | [content.md](../../skills/dv365-ppt-generation/references/content.md) → [authoring/prompts.py](../../authoring/prompts.py) 的页面内容提示 |
| [design_prompts.py](design_prompts.py)：全局规则、页面类型、`get_composition_briefs_prompt`、单页指导与自检 | 先定页面意图和信息关系，再定焦点、表达方式、证据充分性与前后页节奏；同级标记一致，流程有方向，指标有口径；内容少可聚焦，不填空造事实 | [outline.md](../../skills/dv365-ppt-generation/references/outline.md)、[content.md](../../skills/dv365-ppt-generation/references/content.md) → [authoring/prompts.py](../../authoring/prompts.py)；转为已有布局与原生 `visual` 字段的内容选择指导 |
| [template_prompts.py](template_prompts.py)：大纲摘要、类型分布、叙事弧线、模板背景与母版规则 | 理解全稿叙事和页面密度；继承模板固定区与视觉语言；主内容区按信息关系组织；不把短内容拉伸为空壳 | [outline.md](../../skills/dv365-ppt-generation/references/outline.md)、[content.md](../../skills/dv365-ppt-generation/references/content.md) → [authoring/prompts.py](../../authoring/prompts.py)；已有模板的可用布局与容量仍是边界 |
| [svg_page_prompts.py](svg_page_prompts.py)：`get_single_slide_svg_prompt`、`get_svg_page_repair_prompt` | 图形服务信息关系；仅使用已提供素材；节点、方向和标记一致；局部修复保持正确身份与关系；区分必须修复和建议改善 | [outline.md](../../skills/dv365-ppt-generation/references/outline.md)、[content.md](../../skills/dv365-ppt-generation/references/content.md) → [authoring/prompts.py](../../authoring/prompts.py) 的原生图示指导；修复原则汇入 [repair.md](../../skills/dv365-ppt-generation/references/repair.md) |
| [speech_script_prompts.py](speech_script_prompts.py)：单页稿、TTS、Humanizer、衔接与修订 | 根据校验后的实际页面独立口播；隐性承接前页；解释而非照念；按页面职责和复杂度控制篇幅；口语化且保留事实；输出仅含最终讲稿 | [notes.md](../../skills/dv365-ppt-generation/references/notes.md) → [authoring/prompts.py](../../authoring/prompts.py) 的独立 Notes 提示；继续使用 `notes/source_refs` JSON 和单段增强边界 |
| [repair_prompts.py](repair_prompts.py)：大纲修复、JSON/内容验证、结构修复、质量与错误恢复 | 按程序发现的错误局部修复；保留正确事实、字段身份、页数和引用；检查结构、类型、范围与必需项，不由模型自行宣布程序验证通过 | [repair.md](../../skills/dv365-ppt-generation/references/repair.md) → [authoring/llm.py](../../authoring/llm.py) 的有界 JSON 修复；不增加无限重试或整稿重写 |
| [system_prompts.py](system_prompts.py)：公共前缀、内容分析、资源规范与风格入口 | 事实准确、输出可解析、受众适配；只使用当前流程确实支持的资源和字段；阶段规则服从当前输出契约 | [system.md](../../skills/dv365-ppt-generation/references/system.md) → [authoring/prompts.py](../../authoring/prompts.py) 中现有 `SYSTEM_PROMPT`、`NOTES_SYSTEM_PROMPT`；保持内容与口播角色分离 |
| [prompt_utils.py](prompt_utils.py)：功能开关解析与页码规则过滤 | 关闭的功能不继续要求生成；指导内容与当前实际配置一致 | [authoring/prompts.py](../../authoring/prompts.py) 按已有 `visuals`、模板与语言功能条件生成规则；不照搬关键词整行删除，也不增加尚未实现的页码开关 |
| [__init__.py](__init__.py)：`PPTPromptsManager` 与兼容转发 | 仅用于理解原库分类和方法索引 | 本文件提供分类映射；运行时由本项目阶段指导入口组织，不实例化上游 manager |

## 能力边界

迁移的是内容规划、信息关系、表达、模板继承、自然口播和修复决策规则。它不会为当前原生 renderer 新增自由定位、动态字体、自定义调色、任意图表类型或新的页面布局能力。视觉焦点和节奏只能在现有模板、布局、文本容量及 `visual` 支持范围内表达；模板未暴露的属性由 renderer 决定，不让模型输出无效控制字段。

以下上游机制保留为参考，未作为本项目运行时能力引入：

- HTML/CSS 完整页面、固定 1280×720 坐标、Flexbox/Grid、DOM 锚点、Jinja 占位符与 HTML 母版生成。
- 任意 SVG 绘制、`data-role/data-box-w` 契约、符号库、SVG 服务端重排、HTML 或 SVG 代码修复。
- Chart.js/ECharts/D3、MathJax、Prism、CSS 动画、Web 字体、CDN、图片服务及 LandPPT provider registry。
- 新建全局设计、逐页构图或风格提炼的额外模型阶段；本地将其判断原则用于现有阶段，不输出未经 schema 支持的 `composition_brief` 等字段。
- 固定第二页目录、强制首尾页、统一 3–5 要点、统一 1–3 分钟、Markdown/代码围栏输出及默认追加开场白或结束语。

修复以现有程序校验反馈为依据，来源引用与内容事实不能由“合理默认值”补造。完整快照使每项适配可追溯，但文件已复制不等于全部上游输出格式都能在本项目执行。

## 完整性验证

校验范围是 manifest 中的 10 个源文件：相对路径集合、长度和 SHA-256 均须与来源一致。本文件及 manifest 是本地说明，不属于上游副本。验证只读取源代码字节，不导入模块；特别是 `design_prompts`、`svg_page_prompts`、`speech_script_prompts` 和上游 manager 的相对依赖仍属于 LandPPT 项目。
