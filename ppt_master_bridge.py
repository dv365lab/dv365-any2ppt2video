"""Use PPT Master's native PPTX export as the narration pipeline input.

The upstream project is read-only. Optional export runs against a local snapshot,
retains the upstream quality gates, and explicitly keeps speaker notes.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import ppt2video


def select_deck(project, deck=None):
    project = Path(project).resolve()
    if not project.is_dir():
        raise ValueError(f"PPT Master 项目目录不存在: {project}")
    if deck:
        candidate = (project / deck).resolve()
        if not candidate.is_relative_to(project):
            raise ValueError("--deck 必须位于所选 PPT Master 项目内")
        if candidate.suffix.lower() != ".pptx" or not candidate.is_file():
            raise ValueError(f"PPTX 不存在: {candidate}")
        return candidate
    candidates = sorted(path for path in (project / "exports").glob("*.pptx")
                        if path.is_file() and path.resolve().is_relative_to(project))
    if not candidates:
        raise ValueError("未找到 exports/*.pptx；先完成 PPT Master 导出，或使用 --export")
    if len(candidates) > 1:
        raise ValueError("找到多个导出，请用 --deck 指定: " + ", ".join(p.name for p in candidates))
    return candidates[0]


def export_command(master_root, project, output, *, quick=False, python=None):
    script = Path(master_root).resolve() / "skills/ppt-master/scripts/svg_to_pptx.py"
    if not script.is_file():
        raise ValueError(f"找不到 PPT Master 导出脚本: {script}")
    executable = str(python or sys.executable)
    if isinstance(python, os.PathLike) or "/" in executable or "\\" in executable:
        executable = str(Path(executable).expanduser().resolve())
    cmd = [executable, str(script), str(Path(project).resolve()),
           "-o", str(Path(output).resolve()), "--with-notes"]
    if quick:
        cmd.append("--quick-generate")
    return cmd


def publish_copy(source, target):
    """Atomic replacement does not follow pre-existing target links or damage it on failure."""
    descriptor, temporary = tempfile.mkstemp(prefix=".ppt-master-", suffix=".pptx", dir=target.parent)
    os.close(descriptor)
    temporary = Path(temporary)
    try:
        shutil.copy2(source, temporary)
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def prepare_deck(project, destination, *, deck=None, export=False,
                 master_root=None, quick=False, python=None):
    project, destination = Path(project).resolve(), Path(destination).resolve()
    if not project.is_dir():
        raise ValueError(f"项目目录不存在: {project}")
    if destination == project or project in destination.parents:
        raise ValueError("接入输出目录必须位于源项目之外，以保持源项目不变")
    destination.mkdir(parents=True, exist_ok=True)
    if not export:
        source = select_deck(project, deck)
        target = destination / source.name
        publish_copy(source, target)
        return target
    if not master_root:
        raise ValueError("--export 需要 --ppt-master-root")
    # Exporter can write validation/ and backup/. Isolate those mutations here.
    with tempfile.TemporaryDirectory(prefix="ppt-master-", dir=destination) as tmp:
        snapshot = Path(tmp) / project.name
        shutil.copytree(project, snapshot, ignore=shutil.ignore_patterns(".git", ".venv", "backup", "exports", "node_modules"))
        generated = Path(tmp) / "generated.pptx"
        cmd = export_command(master_root, snapshot, generated, quick=quick, python=python)
        environment = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        subprocess.run(cmd, check=True, timeout=1800, cwd=snapshot, env=environment)
        if not generated.is_file():
            raise RuntimeError("PPT Master 导出未生成 PPTX")
        target = destination / (project.name + ".pptx")
        publish_copy(generated, target)
    return target


def main(argv=None):
    parser = argparse.ArgumentParser(description="PPT Master 原生 PPTX / 备注 → 讲解视频；-- 后可传递 ppt2video 参数")
    parser.add_argument("project", type=Path)
    parser.add_argument("--deck", help="项目内 exports/...pptx；有多个导出时必须指定")
    parser.add_argument("--destination", type=Path, required=True, help="当前项目内接入目录，不能在源项目内")
    parser.add_argument("--export", action="store_true", help="复制已完成的 PPT Master 项目后重新导出")
    parser.add_argument("--ppt-master-root", type=Path)
    parser.add_argument("--ppt-master-python", type=Path, help="装有 PPT Master 依赖的 Python")
    parser.add_argument("--quick", action="store_true", help="源项目按 Quick 流程生成")
    parser.add_argument("--prepare-only", action="store_true", help="仅准备 PPTX，不出视频")
    # Split at -- so bridge flags and video flags remain unambiguous.
    values = list(sys.argv[1:] if argv is None else argv)
    if "--" in values:
        split = values.index("--")
        values, video_options = values[:split], values[split + 1:]
    else:
        video_options = []
    args = parser.parse_args(values)
    deck = prepare_deck(args.project, args.destination, deck=args.deck, export=args.export,
                        master_root=args.ppt_master_root, quick=args.quick, python=args.ppt_master_python)
    print(f"已准备 PPTX: {deck}", flush=True)
    if not args.prepare_only:
        result = ppt2video.run_pipeline(ppt2video.build_parser().parse_args([str(deck), *video_options]))
        print(json.dumps(result, ensure_ascii=False, default=str, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
        print(f"错误: {exc}", file=sys.stderr)
        sys.exit(1)
