"""Bounded frame pipeline and task-scoped GPU worker protocol."""
import ast
from contextlib import contextmanager
import copy
import json
import os
from pathlib import Path
import queue
import signal
import subprocess
import threading


class FramePipeline:
    def __init__(self, callback, capacity=64):
        self.callback = callback
        self.queue = queue.Queue(maxsize=capacity)
        self.count = 0
        self.error = None
        self.cancelled = threading.Event()
        self.thread = threading.Thread(target=self._consume, daemon=True)
        self.thread.start()

    def _consume(self):
        try:
            while not self.cancelled.is_set():
                try:
                    item = self.queue.get(timeout=0.2)
                except queue.Empty:
                    continue
                if item is None:
                    return
                self.callback(*item)
        except BaseException as error:
            self.error = error

    def _put(self, value):
        while True:
            if self.error:
                raise self.error
            if self.cancelled.is_set():
                raise RuntimeError("帧合成已取消")
            try:
                self.queue.put(value, timeout=0.2)
                return
            except queue.Full:
                continue

    def append(self, frame):
        self._put((self.count, frame))
        self.count += 1

    def finish(self):
        self._put(None)
        self.thread.join()
        if self.error:
            raise self.error

    def cancel(self):
        self.cancelled.set()
        self.thread.join(timeout=5)


@contextmanager
def frame_pipeline_scope():
    pipelines = []
    def create(callback):
        pipeline = FramePipeline(callback)
        pipelines.append(pipeline)
        return pipeline
    try:
        yield create
    finally:
        for pipeline in pipelines:
            pipeline.cancel()
        pipelines.clear()


class _ContinueToReturn(ast.NodeTransformer):
    def visit_Continue(self, node):
        return ast.copy_location(ast.Return(value=None), node)


def transform_inference(source, skip_entry=False):
    """Adapt the pinned upstream's two serial loops without changing its files."""
    tree = ast.parse(source)
    main = next((node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "main"), None)
    if main is None:
        raise RuntimeError("MuseTalk 源码没有 main 函数")
    changed = False
    for owner in ast.walk(main):
        for attribute in ("body", "orelse", "finalbody"):
            block = getattr(owner, attribute, None)
            if not isinstance(block, list):
                continue
            assignment = next((node for node in block if isinstance(node, ast.Assign)
                               and any(isinstance(target, ast.Name) and target.id == "res_frame_list" for target in node.targets)
                               and isinstance(node.value, ast.List) and not node.value.elts), None)
            if assignment is None:
                continue
            blend = next((node for node in block if isinstance(node, ast.For)
                          and any(isinstance(part, ast.Name) and part.id == "res_frame_list" for part in ast.walk(node.iter))), None)
            if blend is None:
                raise RuntimeError("MuseTalk 源码的合成循环无法匹配")
            body = [_ContinueToReturn().visit(copy.deepcopy(node)) for node in blend.body]
            consumer = ast.FunctionDef(name="_consume_generated_frame",
                args=ast.arguments(posonlyargs=[], args=[ast.arg(arg="i"), ast.arg(arg="res_frame")],
                                   vararg=None, kwonlyargs=[], kw_defaults=[], kwarg=None, defaults=[]),
                body=body, decorator_list=[])
            block.insert(block.index(assignment), consumer)
            assignment.value = ast.Call(func=ast.Name(id="_new_frame_pipeline", ctx=ast.Load()),
                                        args=[ast.Name(id="_consume_generated_frame", ctx=ast.Load())], keywords=[])
            block[block.index(blend)] = ast.Expr(value=ast.Call(
                func=ast.Attribute(value=ast.Name(id="res_frame_list", ctx=ast.Load()), attr="finish", ctx=ast.Load()), args=[], keywords=[]))
            changed = True
    if not changed:
        raise RuntimeError("MuseTalk 源码的生成循环无法匹配；需要核对安装版本")
    for node in ast.walk(main):
        if isinstance(node, ast.ExceptHandler) and node.name == "e":
            if any(isinstance(part, ast.Constant) and part.value == "Error occurred during processing:" for part in ast.walk(node)):
                node.body.append(ast.Raise(exc=None, cause=None))
    if skip_entry:
        for node in tree.body:
            if isinstance(node, ast.If) and any(isinstance(part, ast.Name) and part.id == "__name__" for part in ast.walk(node.test)):
                node.body = [part for part in node.body if not (
                    isinstance(part, ast.Expr) and isinstance(part.value, ast.Call)
                    and isinstance(part.value.func, ast.Name) and part.value.func.id == "main")]
    return ast.fix_missing_locations(tree)


def memoize_calls(function):
    values = {}
    def cached(*args, **kwargs):
        key = (repr(args), repr(sorted(kwargs.items())))
        if key not in values:
            values[key] = function(*args, **kwargs)
        return values[key]
    cached.values = values
    return cached


class SessionClient:
    def __init__(self, command, cwd, environment):
        self.command, self.cwd, self.environment = command, cwd, environment
        self.process = None

    def request(self, message):
        if self.process is None:
            self.process = subprocess.Popen(self.command, cwd=self.cwd, env=self.environment,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=None, text=True,
                encoding="utf-8", errors="replace", bufsize=1,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                start_new_session=os.name != "nt")
        if self.process.poll() is not None:
            raise RuntimeError(f"常驻推理进程已退出（{self.process.returncode}）")
        self.process.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
        self.process.stdin.flush()
        response = self.process.stdout.readline()
        if not response:
            raise RuntimeError("常驻推理进程中断，请检查模型日志")
        try:
            result = json.loads(response)
        except ValueError as error:
            raise RuntimeError(f"推理进程响应无效: {response[:500]}") from error
        if not result.get("ok"):
            raise RuntimeError(result.get("error", "常驻推理失败"))
        return result

    def close(self):
        if self.process is None:
            return
        process = self.process
        try:
            if process.poll() is None:
                try:
                    process.stdin.write('{"op":"close"}\n')
                    process.stdin.flush()
                    process.stdin.close()
                    process.wait(timeout=15)
                except (OSError, subprocess.TimeoutExpired):
                    if os.name == "nt":
                        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                                       capture_output=True, timeout=10, creationflags=subprocess.CREATE_NO_WINDOW)
                    else:
                        os.killpg(process.pid, signal.SIGKILL)
                    process.wait(timeout=10)
        finally:
            for stream in (process.stdin, process.stdout):
                if stream and not stream.closed:
                    stream.close()
