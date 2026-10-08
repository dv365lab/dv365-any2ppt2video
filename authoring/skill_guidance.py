"""Load local LandPPT/PPT Master adaptations for each generation stage.

The original skill packages are retained under skills/ for reference;
their scripts and workflow commands are never executed or injected here.
"""
from pathlib import Path
import hashlib

_REFERENCES = Path(__file__).resolve().parents[1] / "skills" / "dv365-ppt-generation" / "references"
_STAGES = {"outline", "content", "notes", "system", "repair"}


def stage_guidance(stage: str) -> str:
    if stage not in _STAGES:
        raise ValueError(f"不支持的 PPT skill 阶段：{stage}")
    path = _REFERENCES / f"{stage}.md"
    try:
        text = path.read_text(encoding="utf-8-sig").strip()
    except (OSError, UnicodeError):
        raise ValueError(f"无法读取本地 PPT skill，请恢复文件：{path}") from None
    if not text:
        raise ValueError(f"本地 PPT skill 内容为空，请恢复文件：{path}")
    return text


def skill_signature(stage: str) -> str:
    parts = [stage_guidance(stage)]
    if stage in {"outline", "content", "notes"}:
        parts.extend(stage_guidance(shared) for shared in ("system", "repair"))
    return hashlib.sha256("\n\n".join(parts).encode("utf-8")).hexdigest()
