# PPT Master skills 导入与本地适配

来源：`F:\try\ppt-master\skills`；导入日期：2026-10-07；上游版本：6.6.0。

源目录实际包含一个 `ppt-master` skill。本次完整复制 13,017 个文件，共 84,749,531 字节，包含 `.claude-plugin/plugin.json` 和 `ppt-master/` 下的 skill、工作流、参考文档、脚本及测试、模板、图标、图片、声音、索引、依赖说明、LICENSE 与第三方版权说明。排除运行时 `__pycache__` 和 `.pyc`。全部源文件保持原字节，[manifest.json](manifest.json) 记录相对路径、字节数和 SHA-256。

原始包在 [skills/ppt-master](../../skills/ppt-master/SKILL.md)，原有 LandPPT 导入继续保留。源包与副本的 attribution guard 均已执行通过；本地适配写在 [dv365-ppt-generation](../../skills/dv365-ppt-generation/SKILL.md)，不修改上游文件。原包的作者、MIT 许可及各资源的第三方说明保持可追溯。

## 实际接入的规则

| 上游规则或资源 | 本项目中的适配 |
|---|---|
| `references/plan-core.md`、`strategist.md`，沟通模式与阅读方式 | 大纲先明确听众要理解的任务、信息关系、依据和前后分工；演讲与视频页面保留定位用的信息，解释细节进入 Notes。保持当前用户页数和模板约束 |
| `references/executor-structure.md` | 先区分顺序、连接、父子、归属、对照和交叠，再映射到现有 flow、sequence、architecture、comparison 或文字布局；不从节点数量、对称排版或常见图形推导事实关系 |
| `references/executor-base.md`、`shared-standards-core.md` | 区分核心结论、证据和辅助说明；同级标签和术语保持一致，复杂内容按关系分组，使用明确文字区分含义，尊重模板和可读容量 |
| `references/executor-chart.md`、`executor-table.md`、`executor-visualization.md` | 保留源数据的单位、比较口径、条件与关系，模板示例不是事实；完整资源包不扩大当前 JSON 支持的图表类型或素材白名单 |
| `references/executor-notes.md` | 最终页面是讲稿依据；程序从实际渲染 JSON 提取可见信息组，保留节点细节、连线方向、对比和限制，用于内部语义覆盖检查。完整页讲稿覆盖独立含义，片段增强限定当前段；按理解顺序讲解而非按字段或标签照念 |
| `references/video-design.md` | 按连贯视觉状态或理解步骤规划页面，持续跟踪同一系统时保留角色和方向感；页面负责定位、Notes 负责解释，不按每句话或每条字幕机械换页 |
| `workflows/governance/failure-recovery.md` 及共同质量规则 | 在最浅的出错层局部修复，来源缺口不通过绘图或讲稿猜测补齐，保留已正确的事实、其他页面和原稿控制结构 |

运行时依旧按阶段读取 `skills/dv365-ppt-generation/references/{outline,content,notes,system,repair}.md`。所有有效规则计入对应阶段的缓存签名；本轮 Notes 请求结构也升级了版本。文件复制和目录索引本身不进入模型上下文。

## 完整保留的能力与使用边界

全部工作流、设计模式、视觉风格、模板族、图表与表格模板、SVG 图标、图片和音效均已导入，可供明确选择的后续扩展和原生 PPT Master 工作流使用。原始脚本保留其自身的入口、依赖、attribution guard、路由和执行检查。本次没有自动安装这些脚本的全部依赖，也没有自动运行它们。

当前资料生成器仍采用自己的 JSON、原生 PPTX 渲染、模板容量校验、配音和视频流程。导入不会自动新增任意 SVG 作者模式、全部图表类型、自由几何与字体设置、动画编排、模板工作区转换、原生 roundtrip、图片生成或声音混音功能。相关实现与资源完整保留，但不让模型输出当前渲染器不认识的字段或调用未经选择的脚本。

上游“整套一次写入 `notes/total.md`”的规则在本地适配为“全部页面校验后按页顺序生成、使用前后文并检查当前页覆盖”，以保持现有有界重试、缓存和逐页续跑。TTS 的纯文本与语义覆盖要求已采用；Markdown 页分隔和数字读法由本项目现有的写入、发音及控制标记机制处理。

## 验证范围

导入完整性检查读取 manifest 中全部源文件和本地副本，核对路径、长度和 SHA-256。阶段规则与 Notes 信息组有针对性回归；完整生成验证检查真实模型请求、PPTX 写入、图示内容及禁止模型调用后的缓存续跑。源包文件保持原样，后续本地规则修改只更新适配文件。
