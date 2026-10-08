"""Explicit, narrowly versioned MMDetection compatibility patch for the GPU venv.

MMDetection 3.3.0 rejects MMCV 2.2 at import. Windows cu128 wheels used here are 2.2.
This modifies only the declared upper bound, never the reported package version.
Real MuseTalk inference must still pass to validate the exercised functionality.
"""
import importlib.metadata
from pathlib import Path

OLD = "mmcv_maximum_version = '2.2.0'"
NEW = "mmcv_maximum_version = '2.3.0'  # ppt2video: tested MMCV 2.2 Windows cu128 compatibility"


def patch_source(source):
    if NEW in source:
        return source
    if source.count(OLD) != 1:
        raise RuntimeError("Unknown MMDetection version guard; refusing automatic modification")
    return source.replace(OLD, NEW, 1)


def main():
    distribution = importlib.metadata.distribution("mmdet")
    mmcv = importlib.metadata.version("mmcv")
    if distribution.version != "3.3.0" or mmcv != "2.2.0+a8073c7pt2.7.1cu128":
        raise RuntimeError(f"Compatibility patch only supports mmdet 3.3.0 / tested MMCV wheel, got {distribution.version}/{mmcv}")
    path = Path(distribution.locate_file("mmdet/__init__.py"))
    source = path.read_text(encoding="utf-8")
    patched = patch_source(source)
    if source != patched:
        backup = path.with_name("__init__.pre_ppt2video_patch.txt")
        if not backup.exists():
            backup.write_text(source, encoding="utf-8")
        path.write_text(patched, encoding="utf-8")
    print(f"Explicit MMDetection compatibility bound 2.2 -> 2.3: {path}")


if __name__ == "__main__":
    main()
