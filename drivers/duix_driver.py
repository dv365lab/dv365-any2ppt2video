"""Duix Avatar local /easy API adapter with an explicitly shared Docker directory."""
from __future__ import annotations
import argparse
import json
from pathlib import Path, PurePosixPath
import shutil
import time
from urllib.request import Request, urlopen
from urllib.parse import urlencode
import uuid


def request_json(url, payload=None, timeout=30):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = Request(url, data=data, headers={"Content-Type": "application/json"})
    with urlopen(request, timeout=timeout) as response:
        return json.load(response)


def result_path(shared: Path, result: str, server_root: str) -> Path:
    path = result.replace("\\", "/")
    prefix = server_root.rstrip("/")
    if prefix and path.startswith(prefix + "/"):
        path = path[len(prefix) + 1:]
    if PurePosixPath(path).is_absolute() or ":" in path:
        raise ValueError("Duix output is not inside the configured shared directory")
    resolved = (shared / path).resolve()
    if not resolved.is_relative_to(shared.resolve()):
        raise ValueError("Duix returned an output outside the shared directory")
    return resolved


def generate(audio, ref, out, shared, endpoint="http://127.0.0.1:8383/easy", server_root="",
             timeout=1800.0, poll_interval=2.0):
    shared = Path(shared).resolve()
    if not shared.is_dir():
        raise FileNotFoundError("--shared-dir must be the existing Docker-mounted asset directory")
    code = uuid.uuid4().hex
    job = shared / "ppt2video_jobs" / code
    job.mkdir(parents=True)
    audio_copy, ref_copy = job / ("audio" + Path(audio).suffix), job / ("ref" + Path(ref).suffix)
    shutil.copyfile(audio, audio_copy)
    shutil.copyfile(ref, ref_copy)
    def remote_path(source):
        relative = source.relative_to(shared).as_posix()
        return server_root.rstrip("/") + "/" + relative if server_root else relative
    payload = {"audio_url": remote_path(audio_copy), "video_url": remote_path(ref_copy),
               "code": code, "chaofen": 0, "watermark_switch": 0, "pn": 1}
    response = request_json(endpoint.rstrip("/") + "/submit", payload)
    if response.get("code") != 10000:
        raise RuntimeError(f"Duix rejected submission: {response}")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        response = request_json(endpoint.rstrip("/") + "/query?" + urlencode({"code": code}))
        if response.get("code") != 10000:
            raise RuntimeError(f"Duix query failed: {response}")
        data = response.get("data", {})
        if data.get("status") == 3:
            raise RuntimeError(f"Duix generation failed: {data.get('msg', data)}")
        if data.get("status") == 2:
            source = result_path(shared, data["result"], server_root)
            if not source.is_file() or not source.stat().st_size:
                raise RuntimeError(f"Duix result is not visible through the shared directory: {source}")
            output = Path(out).resolve()
            output.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, output)
            return output
        time.sleep(min(poll_interval, max(0, deadline - time.monotonic())))
    raise TimeoutError(f"Duix timed out after {timeout}s (task {code}); staged inputs retained at {job}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audio", required=True)
    parser.add_argument("--ref", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--shared-dir", required=True)
    parser.add_argument("--server-root", default="", help="Docker-side path prefix; default uses paths relative to asset root")
    parser.add_argument("--endpoint", default="http://127.0.0.1:8383/easy")
    parser.add_argument("--timeout", type=float, default=1800)
    parser.add_argument("--poll-interval", type=float, default=2)
    args = parser.parse_args(argv)
    if args.timeout <= 0 or args.poll_interval <= 0:
        parser.error("Timeout and poll interval must be positive")
    if Path(args.out).resolve() in (Path(args.audio).resolve(), Path(args.ref).resolve()):
        parser.error("Output must differ from inputs")
    print(generate(args.audio, args.ref, args.out, args.shared_dir, args.endpoint,
                   args.server_root, args.timeout, args.poll_interval))


if __name__ == "__main__":
    main()
