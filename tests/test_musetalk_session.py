import ast
import sys
import tempfile
import unittest
from pathlib import Path

from drivers.musetalk_session import FramePipeline, transform_inference, SessionClient, memoize_calls, frame_pipeline_scope


class SessionTests(unittest.TestCase):
    def test_failed_producer_scope_stops_waiting_consumer(self):
        pipeline = None
        with self.assertRaisesRegex(RuntimeError, "producer stopped"):
            with frame_pipeline_scope() as create:
                pipeline = create(lambda i, frame: None)
                raise RuntimeError("producer stopped")
        self.assertFalse(pipeline.thread.is_alive())

    def test_frames_stay_ordered_and_callback_failure_propagates(self):
        values = []
        pipeline = FramePipeline(lambda i, frame: values.append((i, frame)), capacity=2)
        for i in range(20):
            pipeline.append(i * 2)
        pipeline.finish()
        self.assertEqual(values, [(i, i * 2) for i in range(20)])
        broken = FramePipeline(lambda i, frame: (_ for _ in ()).throw(ValueError("blend failed")), capacity=1)
        with self.assertRaisesRegex(ValueError, "blend failed"):
            broken.append(1)
            broken.finish()
        broken.cancel()

    def test_model_factory_is_called_once_for_matching_arguments(self):
        calls = []
        def load(path, device="cuda"):
            calls.append(path)
            return object()
        cached = memoize_calls(load)
        self.assertIs(cached("weights", device="cuda"), cached("weights", device="cuda"))
        cached("other", device="cuda")
        self.assertEqual(calls, ["weights", "other"])

    def test_transformed_loop_preserves_skipped_frames_and_finishes(self):
        source = '''
def main(args):
    try:
        res_frame_list = []
        for batch in [[10, 11], [12, 13]]:
            for res_frame in batch:
                res_frame_list.append(res_frame)
        for i, res_frame in enumerate(tqdm(res_frame_list)):
            if res_frame == 11:
                continue
            args.append((i, res_frame))
    except Exception as e:
        print(e)
'''
        tree = transform_inference(source)
        namespace = {"_new_frame_pipeline": lambda callback: FramePipeline(callback), "tqdm": lambda value: value}
        exec(compile(tree, "fixture", "exec"), namespace)
        output = []
        namespace["main"](output)
        self.assertEqual(output, [(0, 10), (2, 12), (3, 13)])

    def test_one_worker_handles_two_requests_and_shuts_down(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = Path(directory) / "worker.py"
            worker.write_text('import json,sys\ncount=0\nfor line in sys.stdin:\n request=json.loads(line)\n if request["op"]=="close":break\n count+=1\n print(json.dumps({"ok":True,"count":count}),flush=True)\n', encoding="utf-8")
            client = SessionClient([sys.executable, "-u", str(worker)], Path(directory), None)
            first = client.request({"op": "generate"})
            pid = client.process.pid
            second = client.request({"op": "generate"})
            self.assertEqual((first["count"], second["count"]), (1, 2))
            self.assertEqual(pid, client.process.pid)
            client.close()
            self.assertIsNotNone(client.process.poll())

    def test_worker_error_is_reported_and_worker_can_be_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = Path(directory) / "worker.py"
            worker.write_text('import json,sys\nfor line in sys.stdin:\n request=json.loads(line)\n if request["op"]=="close":break\n print(json.dumps({"ok":False,"error":"CUDA job failed"}),flush=True)\n', encoding="utf-8")
            client = SessionClient([sys.executable, "-u", str(worker)], Path(directory), None)
            try:
                with self.assertRaisesRegex(RuntimeError, "CUDA job failed"):
                    client.request({"op": "generate"})
            finally:
                client.close()
            self.assertIsNotNone(client.process.poll())


if __name__ == "__main__":
    unittest.main()
