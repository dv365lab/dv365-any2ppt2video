"""Download the official MuseTalk inference weights and record their revisions/hashes."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.parse import quote
import shutil
import time

MODELS = [
    ("TMElyralab/MuseTalk", "", ["musetalkV15/musetalk.json", "musetalkV15/unet.pth"]),
    ("stabilityai/sd-vae-ft-mse", "sd-vae", ["config.json", "diffusion_pytorch_model.bin"]),
    ("openai/whisper-tiny", "whisper", ["config.json", "pytorch_model.bin", "preprocessor_config.json"]),
    ("yzd-v/DWPose", "dwpose", ["dw-ll_ucoco_384.pth"]),
    ("ManyOtherFunctions/face-parse-bisent", "face-parse-bisent", ["79999_iter.pth", "resnet18-5c106cde.pth"]),
]


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(8 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download(url, path, expected_hash=None, expected_size=None):
    """Resume interrupted HTTPS downloads, validate bytes before exposing final path."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file() and (expected_size is None or path.stat().st_size == expected_size):
        if expected_hash is None or digest(path) == expected_hash:
            return
    temporary = path.with_suffix(path.suffix + ".part")
    if temporary.is_file() and expected_size is not None and temporary.stat().st_size == expected_size:
        if expected_hash is None or digest(temporary) == expected_hash:
            temporary.replace(path)
            return
        temporary.unlink()
    for attempt in range(3):
        offset = temporary.stat().st_size if temporary.exists() else 0
        try:
            headers = {"User-Agent": "ppt2video-gpu-verify/1.0"}
            if offset:
                headers["Range"] = f"bytes={offset}-"
            with urlopen(Request(url, headers=headers), timeout=120) as response:
                append = offset and response.status == 206
                written = offset if append else 0
                checkpoint = written
                with temporary.open("ab" if append else "wb") as target:
                    for chunk in iter(lambda: response.read(4 << 20), b""):
                        target.write(chunk)
                        written += len(chunk)
                        if written - checkpoint >= 128 << 20:
                            print(f"{path.name}: {written / (1 << 20):.0f} MiB", flush=True)
                            checkpoint = written
            if expected_size is not None and temporary.stat().st_size != expected_size:
                raise RuntimeError(f"Incomplete download {path}: {temporary.stat().st_size}/{expected_size}")
            if expected_hash and digest(temporary) != expected_hash:
                temporary.unlink()
                raise RuntimeError(f"SHA256 mismatch: {path}")
            temporary.replace(path)
            return
        except Exception:
            if attempt == 2:
                raise
            time.sleep(attempt + 1)


def parallel_download(url, path, expected_hash, expected_size, connections=4):
    """Keep a preexisting sequential prefix; fetch validated byte ranges alongside it."""
    if path.is_file() and path.stat().st_size == expected_size and digest(path) == expected_hash:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    prefix = path.with_suffix(path.suffix + ".part")
    offset = prefix.stat().st_size if prefix.exists() else 0
    if offset > expected_size:
        raise ValueError(f"Partial download larger than expected model: {prefix}")
    ranges = [(start, min(start + (128 << 20), expected_size) - 1)
              for start in range(offset, expected_size, 128 << 20)]

    def fetch(bounds):
        start, end = bounds
        chunk_path = path.with_suffix(path.suffix + f".range-{start}-{end}")
        for attempt in range(3):
            current = chunk_path.stat().st_size if chunk_path.exists() else 0
            if current == end - start + 1:
                return chunk_path
            request_start = start + current
            try:
                headers = {"Range": f"bytes={request_start}-{end}", "User-Agent": "ppt2video-gpu-verify/1.0"}
                with urlopen(Request(url, headers=headers), timeout=120) as response:
                    expected = f"bytes {request_start}-{end}/{expected_size}"
                    if response.status != 206 or response.headers.get("Content-Range") != expected:
                        raise RuntimeError(f"Server did not honor exact Range {expected}: {response.status}, {response.headers.get('Content-Range')}")
                    with chunk_path.open("ab") as target:
                        for block in iter(lambda: response.read(4 << 20), b""):
                            target.write(block)
                if chunk_path.stat().st_size != end - start + 1:
                    raise RuntimeError(f"Incomplete range {start}-{end}")
                print(f"{path.name}: range {start // (1 << 20)}-{(end+1) // (1 << 20)} MiB ready", flush=True)
                return chunk_path
            except Exception:
                if attempt == 2:
                    raise
                time.sleep(attempt + 1)

    print(f"{path.name}: retained {offset // (1 << 20)} MiB prefix; {connections} download connections", flush=True)
    with ThreadPoolExecutor(max_workers=connections) as pool:
        pieces = list(pool.map(fetch, ranges))
    assembled = path.with_suffix(path.suffix + ".assembled")
    with assembled.open("wb") as target:
        if prefix.exists():
            with prefix.open("rb") as source:
                shutil.copyfileobj(source, target, 8 << 20)
        for piece in pieces:
            with piece.open("rb") as source:
                shutil.copyfileobj(source, target, 8 << 20)
    if assembled.stat().st_size != expected_size or digest(assembled) != expected_hash:
        raise RuntimeError(f"Combined model SHA256/size mismatch: {assembled}; partial files retained")
    assembled.replace(path)
    for temporary in [prefix, *pieces]:
        temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--models", required=True, type=Path)
    parser.add_argument("--torch-home", required=True, type=Path)
    parser.add_argument("--connections", type=int, default=4)
    args = parser.parse_args()
    if not 1 <= args.connections <= 16:
        parser.error("--connections must be between 1 and 16")
    manifest = []
    endpoint = os.environ.get("HF_ENDPOINT", "https://huggingface.co").rstrip("/")
    for repo, folder, files in MODELS:
        with urlopen(f"{endpoint}/api/models/{repo}?blobs=true", timeout=60) as response:
            info = json.load(response)
        revision = info["sha"]
        siblings = {item["rfilename"]: item for item in info["siblings"]}
        for name in files:
            print(f"Checking/downloading {repo}@{revision}: {name}", flush=True)
            path = args.models / folder / name
            metadata = siblings[name]
            expected_hash = metadata.get("lfs", {}).get("sha256")
            url = f"{endpoint}/{repo}/resolve/{revision}/{quote(name)}"
            if expected_hash and metadata.get("size", 0) > 256 << 20 and args.connections > 1:
                parallel_download(url, path, expected_hash, metadata["size"], args.connections)
            else:
                download(url, path, expected_hash=expected_hash, expected_size=metadata.get("size"))
            manifest.append({"repo": repo, "revision": revision, "file": name, "sha256": digest(path)})
    detector = args.torch_home / "hub/checkpoints/s3fd-619a316812.pth"
    detector.parent.mkdir(parents=True, exist_ok=True)
    url = "https://www.adrianbulat.com/downloads/python-fan/s3fd-619a316812.pth"
    download(url, detector)
    manifest.append({"url": url, "file": str(detector), "sha256": digest(detector)})
    (args.models / "download_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
