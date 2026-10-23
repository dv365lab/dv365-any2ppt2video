import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from pptx import Presentation
from pptx.util import Inches

from authoring.llm import LLMConfig, LLMError
from authoring.ppt_notes import enhance_ppt_notes, read_ppt_notes, save_ppt_notes
from ppt2video import parse_notes, parse_avatar


class Endpoint(BaseHTTPRequestHandler):
    responses = []
    requests = []

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.requests.append((self.path, data))
        status, payload = self.responses.pop(0)
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def response(notes, index=1):
    return (200, {"choices": [{"message": {"content": json.dumps({"notes": notes, "source_refs": [f"ppt_slide_{index:03d}"]}, ensure_ascii=False)}, "finish_reason": "stop"}]})


def make_deck(path, notes=("已有讲稿", "")):
    deck = Presentation()
    for index, note in enumerate(notes, 1):
        page = deck.slides.add_slide(deck.slide_layouts[1])
        page.shapes.title.text = f"主题 {index}"
        page.placeholders[1].text = f"第 {index} 页的已确认事实与边界。"
        if note is not None:
            page.notes_slide.notes_text_frame.text = note
    deck.save(path)
    return path


class NotesEditorTests(unittest.TestCase):
    def test_save_preserves_slide_part_names_after_deletion_or_reordering(self):
        cases = [
            (("旧稿 1", "旧稿 2", "旧稿 3"), (3,)),
            (("旧稿 1", "旧稿 2", "旧稿 3"), (2, 3)),
            ((None, None, None), (2, 3)),
            (("旧稿 1", None, "旧稿 3"), (3, 2, 1)),
        ]
        for notes, order in cases:
            with self.subTest(notes=notes, order=order), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                source = make_deck(root / "source.pptx", notes)
                deck = Presentation(source)
                slide_ids = deck.slides._sldIdLst
                original_ids = list(slide_ids)
                for index, slide_id in enumerate(original_ids, 1):
                    slide_ids.remove(slide_id)
                    if index not in order:
                        deck.part.drop_rel(slide_id.rId)
                for index in order:
                    slide_ids.append(original_ids[index - 1])
                deck.save(source)
                before = source.read_bytes()
                edits = {index: f"新讲稿 {index}" for index in range(1, len(order) + 1)}

                result = save_ppt_notes(source, edits, root / "notes.pptx")

                self.assertEqual(source.read_bytes(), before)
                pages = read_ppt_notes(result["pptx"])
                self.assertEqual([page["title"] for page in pages], [f"主题 {index}" for index in order])
                self.assertEqual([page["notes"] for page in pages], list(edits.values()))
                with ZipFile(source) as old, ZipFile(result["pptx"]) as new:
                    slide_names = {name for name in old.namelist() if name.startswith("ppt/slides/slide")}
                    self.assertEqual(slide_names, {name for name in new.namelist() if name.startswith("ppt/slides/slide")})
                    for name in slide_names:
                        self.assertEqual(old.read(name), new.read(name), name)
                    for index, original_index in enumerate(order, 1):
                        if notes[original_index - 1] is not None:
                            rels = f"ppt/slides/_rels/slide{original_index}.xml.rels"
                            self.assertEqual(old.read(rels), new.read(rels), rels)

    def test_first_notes_master_is_created_without_changing_slide_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = make_deck(root / "source.pptx", (None, None))
            self.assertTrue(all(not page.has_notes_slide for page in Presentation(source).slides))
            result = save_ppt_notes(source, {1: "第一次添加第一页面备注", 2: "第一次添加第二页面备注"}, root / "notes.pptx")
            self.assertEqual([page["notes"] for page in read_ppt_notes(result["pptx"])], ["第一次添加第一页面备注", "第一次添加第二页面备注"])
            with ZipFile(source) as old, ZipFile(result["pptx"]) as new:
                for name in old.namelist():
                    if name.startswith("ppt/slides/slide"):
                        self.assertEqual(old.read(name), new.read(name))

    def test_no_change_editor_save_keeps_file_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = make_deck(Path(tmp) / "source.pptx")
            original = source.read_bytes()
            save_ppt_notes(source, {1: "已有讲稿", 2: ""})
            self.assertEqual(source.read_bytes(), original)

    def test_save_notes_only_preserves_original_slide_and_template_parts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = make_deck(root / "source.pptx", ("旧稿", None))
            before = source.read_bytes()
            saved = save_ppt_notes(source, {1: "# 注释\n[avatar=off]\n新稿[next]下一步", 2: "新增备注"}, root / "edited.pptx")
            self.assertEqual(source.read_bytes(), before)
            self.assertEqual(read_ppt_notes(saved["pptx"])[1]["notes"], "新增备注")
            with ZipFile(source) as old, ZipFile(saved["pptx"]) as new:
                for name in old.namelist():
                    if name.startswith(("ppt/slides/slide", "ppt/slideMasters/", "ppt/slideLayouts/", "ppt/theme/", "ppt/media/")):
                        self.assertEqual(old.read(name), new.read(name), name)
            self.assertEqual(saved["edited_pages"], [1, 2])
            self.assertEqual(saved["slide_count"], 2)

    def test_explicit_edit_can_save_in_place_and_rejects_bad_index_before_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = make_deck(Path(tmp) / "source.pptx")
            before = source.read_bytes()
            with self.assertRaises(ValueError):
                save_ppt_notes(source, {3: "不存在的页"})
            self.assertEqual(source.read_bytes(), before)
            result = save_ppt_notes(source, {1: "编辑者明确保存的稿子"})
            self.assertEqual(Path(result["pptx"]), source.resolve())
            self.assertEqual(read_ppt_notes(source)[0]["notes"], "编辑者明确保存的稿子")


class PPTNotesHTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Endpoint)
        cls.worker = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.worker.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.worker.join()

    def setUp(self):
        Endpoint.responses = []
        Endpoint.requests = []

    def config(self):
        return LLMConfig.from_mapping({"model": "notes-contract", "base_url": f"http://127.0.0.1:{self.server.server_port}/v1",
            "api_key": "private-test-key", "retries": 0, "repair_retries": 0}, env={})

    def test_real_client_enhances_text_spans_and_keeps_all_controls_and_empty_steps(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old = "# 编辑者注释不能朗读\n[avatar=off][dur=6]\n第一段\n[pause=0.5]\n第二段[next]\n第三段\n[next]\n"
            source = make_deck(root / "source.pptx", (old, "[skip]此页原样保留", "隐藏页稿子"))
            deck = Presentation(source)
            deck.slides[2]._element.set("show", "0")
            deck.save(source)
            before = source.read_bytes()
            Endpoint.responses = [response("增强第一段：解释本页已确认的事实。"), response("增强第二段：说明相关边界。"), response("增强第三段：与下一部分自然衔接。")]
            result = enhance_ppt_notes(source, root / "notes.pptx", config=self.config(), work_dir=root / "work", progress=lambda _: None)
            self.assertEqual(len(Endpoint.requests), 3)
            self.assertTrue(all(path == "/v1/chat/completions" for path, _ in Endpoint.requests))
            notes = read_ppt_notes(result["pptx"])
            self.assertIn("# 编辑者注释不能朗读", notes[0]["notes"])
            self.assertEqual(parse_avatar(notes[0]["notes"]), "off")
            self.assertEqual([s.kind for s in parse_notes(old)[0]], [s.kind for s in parse_notes(notes[0]["notes"])[0]])
            self.assertEqual(parse_notes(notes[0]["notes"])[2], 6)
            self.assertEqual(notes[1]["notes"], "[skip]此页原样保留")
            self.assertEqual(notes[2]["notes"], "隐藏页稿子")
            self.assertTrue(notes[2]["hidden"])
            self.assertEqual(source.read_bytes(), before)
            self.assertNotIn("编辑者注释不能朗读", json.dumps(Endpoint.requests, ensure_ascii=False))
            self.assertNotIn("private-test-key", json.dumps(result, ensure_ascii=False))
            second = enhance_ppt_notes(source, root / "notes.pptx", config=self.config(), work_dir=root / "work", progress=lambda _: None)
            self.assertEqual(len(Endpoint.requests), 3)
            self.assertEqual(second["cached_pages"], [1])

    def test_missing_mode_and_slide_selection_only_call_selected_missing_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = make_deck(root / "source.pptx", ("已有原稿", "", ""))
            Endpoint.responses = [response("第 2 页的模型讲稿，依据页面事实说明边界。", 2)]
            result = enhance_ppt_notes(source, root / "notes.pptx", config=self.config(), mode="missing", slide_indices=[1, 2], work_dir=root / "work", progress=lambda _: None)
            self.assertEqual(len(Endpoint.requests), 1)
            notes = read_ppt_notes(result["pptx"])
            self.assertEqual(notes[0]["notes"], "已有原稿")
            self.assertIn("模型讲稿", notes[1]["notes"])
            self.assertEqual(notes[2]["notes"], "")

    def test_failure_retains_successful_cache_and_resumes_without_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = make_deck(root / "source.pptx", ("", ""))
            target = root / "notes.pptx"
            Endpoint.responses = [response("第一页面模型已经完成的讲稿。"), (500, {"error": "failed"})]
            with self.assertRaises(LLMError):
                enhance_ppt_notes(source, target, config=self.config(), work_dir=root / "work", progress=lambda _: None)
            self.assertFalse(target.exists())
            Endpoint.responses = [response("第二页面恢复后生成的讲稿。", 2)]
            result = enhance_ppt_notes(source, target, config=self.config(), work_dir=root / "work", progress=lambda _: None)
            self.assertEqual(len(Endpoint.requests), 3)
            self.assertEqual(result["cached_pages"], [1])
            self.assertEqual(result["generated_pages"], [2])

    def test_unowned_output_cannot_be_replaced_by_enhancement(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = make_deck(root / "source.pptx")
            output = root / "another.pptx"
            output.write_bytes(b"unrelated existing file")
            with self.assertRaises(ValueError):
                enhance_ppt_notes(source, output, config=self.config(), work_dir=root / "work", progress=lambda _: None)
            self.assertEqual(output.read_bytes(), b"unrelated existing file")
            self.assertFalse(Endpoint.requests)

    def test_comment_only_notes_get_speech_on_new_line_without_reading_the_comment(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = make_deck(root / "source.pptx", ("# 编辑者私有提示",))
            Endpoint.responses = [response("本页讲解已经确认的主题事实。")]
            result = enhance_ppt_notes(source, root / "notes.pptx", config=self.config(), work_dir=root / "work", progress=lambda _: None)
            notes = read_ppt_notes(result["pptx"])[0]["notes"]
            self.assertTrue(notes.startswith("# 编辑者私有提示\n"))
            self.assertEqual(parse_notes(notes)[0][0].text, "本页讲解已经确认的主题事实。")
            self.assertNotIn("编辑者私有提示", json.dumps(Endpoint.requests, ensure_ascii=False))

    def test_tables_chart_values_and_adjacent_context_are_sent_as_evidence(self):
        from pptx.chart.data import CategoryChartData
        from pptx.enum.chart import XL_CHART_TYPE
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = make_deck(root / "data.pptx", ("", ""))
            deck = Presentation(source)
            page = deck.slides[0]
            table = page.shapes.add_table(2, 2, Inches(.5), Inches(2), Inches(4), Inches(1)).table
            for row, cells in zip(table.rows, (("地址", "目标"), ("0x1000", "存储器 A"))):
                for cell, text in zip(row.cells, cells):
                    cell.text = text
            chart = CategoryChartData()
            chart.categories = ["读", "写"]
            chart.add_series("事务数量", [10, 20])
            page.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(5), Inches(2), Inches(4), Inches(2), chart)
            deck.save(source)
            Endpoint.responses = [response("第一页面解释地址表与图表中的事务数量。"), response("第二页面承接上一页的数据约定。", 2)]
            enhance_ppt_notes(source, root / "notes.pptx", config=self.config(), work_dir=root / "work", progress=lambda _: None)
            first = json.dumps(Endpoint.requests[0], ensure_ascii=False)
            second = json.dumps(Endpoint.requests[1], ensure_ascii=False)
            for term in ("0x1000", "存储器 A", "事务数量", "10.0", "20.0"):
                self.assertIn(term, first)
            self.assertIn("第一页面解释地址表与图表中的事务数量", second)
            self.assertIn("主题 2", first)

    def test_changed_requirements_do_not_reuse_old_model_prose(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = make_deck(root / "source.pptx", ("",))
            Endpoint.responses = [response("原始要求下的真实模型讲稿。"), response("新要求下重新生成的模型讲稿。")]
            enhance_ppt_notes(source, root / "notes.pptx", config=self.config(), work_dir=root / "work", progress=lambda _: None)
            result = enhance_ppt_notes(source, root / "notes.pptx", config=self.config(), work_dir=root / "work", requirements="面向新受众", progress=lambda _: None)
            self.assertEqual(len(Endpoint.requests), 2)
            self.assertEqual(result["generated_pages"], [1])

    def test_changed_speech_prompt_does_not_reuse_old_model_prose(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = make_deck(root / "source.pptx", ("",))
            Endpoint.responses = [response("旧提示词生成的讲稿。"), response("新提示词生成的自然口播。")]
            options = dict(config=self.config(), work_dir=root / "work", progress=lambda _: None)
            with patch("authoring.ppt_notes.NOTES_PROMPT_VERSION", "old", create=True):
                enhance_ppt_notes(source, root / "notes.pptx", **options)
            with patch("authoring.ppt_notes.NOTES_PROMPT_VERSION", "new", create=True):
                result = enhance_ppt_notes(source, root / "notes.pptx", **options)
                enhance_ppt_notes(source, root / "notes.pptx", **options)
            self.assertEqual(len(Endpoint.requests), 2)
            self.assertEqual(result["generated_pages"], [1])
            self.assertEqual(read_ppt_notes(result["pptx"])[0]["notes"], "新提示词生成的自然口播。")

    def test_fixed_segment_target_reaches_speech_prompt_without_auto_contradiction(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = make_deck(root / "source.pptx", ("原稿第一段[next]原稿第二段",))
            Endpoint.responses = [response("先结合时钟说明复位发生的条件。" * 3),
                                  response("再检查释放后电路应当达到的状态。" * 3)]
            result = enhance_ppt_notes(source, root / "notes.pptx", config=self.config(), notes_words=120,
                                       work_dir=root / "work", progress=lambda _: None)
            for _, request in Endpoint.requests:
                prompt = request["messages"][1]["content"]
                self.assertIn("约 60", prompt)
                self.assertNotIn("没有固定字数目标", prompt)
            self.assertIn("[next]", read_ppt_notes(result["pptx"])[0]["notes"])

    def test_changed_local_notes_skill_invalidates_existing_ppt_prose(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = make_deck(root / "source.pptx", ("",))
            Endpoint.responses = [response("初始规则的讲稿。"), response("更新规则后的讲稿。")]
            options = dict(config=self.config(), work_dir=root / "work", progress=lambda _: None)
            with patch("authoring.ppt_notes.skill_signature", return_value="before"):
                enhance_ppt_notes(source, root / "notes.pptx", **options)
            with patch("authoring.ppt_notes.skill_signature", return_value="after"):
                result = enhance_ppt_notes(source, root / "notes.pptx", **options)
                enhance_ppt_notes(source, root / "notes.pptx", **options)
            self.assertEqual(len(Endpoint.requests), 2)
            self.assertEqual(read_ppt_notes(result["pptx"])[0]["notes"], "更新规则后的讲稿。")

    def test_source_edit_during_model_call_is_not_overwritten_or_published(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = make_deck(root / "source.pptx", ("旧稿",))
            def change_source(*args, **kwargs):
                save_ppt_notes(source, {1: "用户在模型运行期间编辑了原稿"})
                return "基于旧数据的模型讲稿"
            with patch("authoring.ppt_notes.Planner.generate_notes", side_effect=change_source), self.assertRaisesRegex(RuntimeError, "源 PPT.*改变"):
                enhance_ppt_notes(source, root / "notes.pptx", config=self.config(), work_dir=root / "work", progress=lambda _: None)
            self.assertFalse((root / "notes.pptx").exists())
            self.assertEqual(read_ppt_notes(source)[0]["notes"], "用户在模型运行期间编辑了原稿")


if __name__ == "__main__":
    unittest.main()
