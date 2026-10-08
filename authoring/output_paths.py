"""Title-based output bundles with persistent, atomic name reservations."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re


def safe_title(title: str) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', '_', str(title))
    name = re.sub(r'\s+', ' ', name).strip(' .')[:90].rstrip(' .') or '讲解稿'
    if re.match(r'^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)', name, re.I):
        name = 'PPT_' + name
    return name


def bundle_paths(pptx: Path) -> list[Path]:
    return [pptx, pptx.with_suffix('.mp4'), pptx.with_suffix('.srt'),
            pptx.with_suffix('.chapters.txt'), pptx.with_name(pptx.stem + '_avatar.mp4'),
            pptx.with_name(pptx.stem + '_build'), pptx.with_name(pptx.stem + '_authoring')]


def reserve_output(desired: Path, work: Path, signature: str, *, resume: Path | None = None) -> Path:
    """Different tasks cannot reserve the same name, even before encoding starts.

    Existing unowned artifacts are kept. The caller may resume a name only after
    validating its own cache; the reservation additionally checks task ownership.
    """
    desired, work = Path(desired).resolve(), Path(work).resolve()
    claims = desired.parent / '.authoring' / 'reservations'
    claims.mkdir(parents=True, exist_ok=True)
    owner = {'work': str(work), 'signature': signature}

    def claim_path(path):
        return claims / (hashlib.sha256(str(path).casefold().encode('utf-8')).hexdigest() + '.json')

    def owned(path):
        try:
            return json.loads(claim_path(path).read_text(encoding='utf-8')) == owner
        except (OSError, ValueError):
            return False

    if resume is not None:
        resume = Path(resume).resolve()
        if (resume.parent == desired.parent and resume.suffix.lower() == '.pptx' and
                re.fullmatch(re.escape(desired.stem) + r'(?: \(\d+\))?', resume.stem) and owned(resume)):
            return resume
    for number in range(1, 10000):
        target = desired if number == 1 else desired.with_stem(f'{desired.stem} ({number})')
        # The active explicit work directory is state, not an unrelated artifact.
        if any(path.exists() for path in bundle_paths(target) if path.resolve() != work):
            continue
        try:
            with claim_path(target).open('x', encoding='utf-8') as stream:
                json.dump(owner, stream, ensure_ascii=False)
            return target
        except FileExistsError:
            if owned(target):
                return target
    raise ValueError('同名输出版本过多，请选择新的输出目录或标题')
