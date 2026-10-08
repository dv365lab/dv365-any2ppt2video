# LandPPT skills 导入说明

来源：`F:\try\LandPPT\skills`；导入日期：2026-10-07。

源目录实际存在 1 个 skill：`landppt-ppt-generation`。其 5 个文件及目录根 `README.md` 共 6 个文件按原字节复制，未修改上游内容。原 `README.md` 还列出 `landppt-skills`，但源目录中没有对应目录或 `SKILL.md`，本次没有导入或补造该缺失 skill。

## 原始内容与本地适配

`landppt-ppt-generation` 是调用 LandPPT 服务的 API 编排工具，包含原始 `SKILL.md`、`agents/openai.yaml`、`references/endpoints.md`、`scripts/run_flow.py` 和 `scripts/project_ops.py`。它不是本项目页面内容的提示词库；本项目默认生成流程不调用这些脚本，也不依赖 LandPPT Web 服务。原文保留是为了来源追溯及用户明确选择服务流程时参考。

`dv365-ppt-generation` 是本项目新建的本地适配 skill，不是源目录缺失的 `landppt-skills`。其阶段参考文件供本地大纲、页面内容、独立口播生成使用；约束以本项目的 JSON 数据结构、资料引用、模板容量和用户页数设置为准，不引入服务调用或公开发布行为。

## 手动使用原始 API 工具时

两个原始脚本仅依赖 Python 标准库；`project_ops.py` 的 `argparse.BooleanOptionalAction` 需要 Python 3.9 或更高版本。实际执行服务操作还需要可访问的 LandPPT 服务及用户提供的 API 授权。

脚本默认静态目录由脚本相对位置推导为 `<repo>/src/landppt/web/static`，复制到本项目后该推导路径不再适配。若手动用于真实服务，必须显式传入 `--public-static-dir`，指向该服务真正提供 `/static` 的目录；服务在另一台机器时，本地复制目录不能替代服务端发布。上游脚本的 `LANDPPT_PUBLIC_STATIC_DIR` 环境变量优先于这个参数，也须确保没有冲突。

原始 `run_flow.py` 默认创建分享链接、导出 PDF 并复制成品到公开静态目录；这些是保留的上游行为，不是本项目默认。仅希望生成项目而不执行这些后续行为时，上游提供 `--skip-share-link --default-export-format none`。原始后续操作脚本也包含修改和删除能力；导入文件并不等于执行这些操作。

## 完整性范围

完整性检查覆盖源目录全部 6 个文件的相对路径与 SHA-256；新增的本文件及本地适配 skill 不属于上游副本。`--help` 检查只验证脚本可启动，不连接服务，也不证明远程生成、分享或导出成功。
