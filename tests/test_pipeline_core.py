import argparse
import json
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import MagicMock, patch

from lxml import etree
from pptx import Presentation

import ppt2video as p
from tests.make_sample_pptx import make_sample


class PipelineCore(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.base = Path(cls.tmp.name)
        cls.deck = make_sample(cls.base / 'fixture.pptx')

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_notes_comments_skip_dur_pause_next(self):
        segs, skip, fixed = p.parse_notes('# 提示\n[skip][dur=6] 首句 [pause=1.2] 次句 [next] 尾句')
        self.assertTrue(skip)
        self.assertEqual(6, fixed)
        self.assertEqual(['text', 'pause', 'text', 'next', 'text'], [s.kind for s in segs])
        self.assertEqual(1.2, segs[1].pause)
        self.assertNotIn('提示', ''.join(s.text for s in segs))

    def test_read_slides_hidden_titles_and_avatar(self):
        slides = p.read_slides(self.deck)
        self.assertEqual(10, len(slides))
        self.assertTrue(slides[3].hidden)
        self.assertTrue(slides[4].skip)
        self.assertEqual('关闭数字人', slides[5].title)
        self.assertEqual('off', slides[5].avatar)
        self.assertEqual('bl', slides[6].avatar)

    def test_render_alignment_without_hidden_page(self):
        slides = p.read_slides(self.deck)
        images = [Path(str(i)) for i in range(9)]
        p.assign_images(slides, images, False)
        self.assertIsNone(slides[3].image)
        self.assertTrue(slides[3].skip)
        self.assertEqual(images[3], slides[4].image)

    def test_render_alignment_wrong_count_is_error(self):
        with self.assertRaises(RuntimeError):
            p.assign_images(p.read_slides(self.deck), [Path('one.png')], False)

    def test_unavailable_powerpoint_uses_libreoffice(self):
        args = argparse.Namespace(render='powerpoint', size=(1920, 1080), verbose=False)
        target = self.base / 'slides'
        with patch.object(p, 'render_powerpoint', side_effect=p.PowerPointUnavailable('未注册')), \
             patch.object(p, 'find_soffice', return_value='soffice'), \
             patch.object(p, 'render_soffice', return_value=[target / 'slide-001.png']) as fallback:
            images = p.render_deck(self.deck, target, self.base, args)
        self.assertEqual(images, [target / 'slide-001.png'])
        fallback.assert_called_once_with(self.deck, target, self.base / 'lo_profile', 1920, False)

    def test_powerpoint_document_errors_propagate(self):
        args = argparse.Namespace(render='powerpoint', size=(1920, 1080), verbose=False)
        with patch.object(p, 'render_powerpoint', side_effect=PermissionError('文件无法打开')), \
             patch.object(p, 'render_soffice') as fallback, self.assertRaises(PermissionError):
            p.render_deck(self.deck, self.base / 'slides', self.base, args)
        fallback.assert_not_called()

    def test_three_step_sources(self):
        slides = p.read_slides(self.deck)
        p.attach_step_models(self.deck, slides)
        self.assertEqual(['tags', 'anim', 'paras'], [s.step_source for s in slides[-3:]])
        self.assertEqual([2, 2, 2], [len(s.step_clicks) for s in slides[-3:]])

    def test_step_copy_removes_hidden_shapes_and_animation(self):
        slides = p.read_slides(self.deck)
        p.attach_step_models(self.deck, slides)
        dest = self.base / 'step.pptx'
        p.make_step_deck(self.deck, slides[-3:], 0, dest)
        source, step = Presentation(self.deck), Presentation(dest)
        self.assertEqual(3, len(step.slides))
        self.assertEqual(len(source.slides[7].shapes) - 2, len(step.slides[0].shapes))
        self.assertIsNone(step.slides[1]._element.find(p._qn('p:timing')))
        paragraphs = step.slides[2].shapes[-1].text_frame.paragraphs
        self.assertEqual(['等待请求', '', ''], [q.text for q in paragraphs])
        self.assertIsNotNone(paragraphs[1]._p.find(f'{p._qn("a:pPr")}/{p._qn("a:buNone")}'))

    def test_hidden_paragraph_preserves_font_metrics(self):
        prs = Presentation(self.deck)
        slide = prs.slides[-1]
        box = slide.shapes[-1]
        paragraph = box.text_frame.paragraphs[1]
        # Run-level font metrics are common in imported/ppt-master text.
        run = paragraph.runs[0]
        from pptx.util import Pt
        run.font.size = Pt(36)
        p.apply_hidden(slide._element, set(), {str(box.shape_id): {1}})
        end = paragraph._p.find(p._qn('a:endParaRPr'))
        self.assertIsNotNone(end)
        self.assertEqual('3600', end.get('sz'))

    def test_step_model_enter_exit_auto_and_count_mismatch(self):
        auto = [p.Reveal('exit', 'a')]
        clicks = [[p.Reveal('entr', 'b')], [p.Reveal('exit', 'c')]]
        self.assertEqual({'a', 'b'}, p.hidden_at_step(auto, clicks, 0, 3)[0])
        self.assertEqual({'a'}, p.hidden_at_step(auto, clicks, 1, 3)[0])
        self.assertEqual({'a', 'c'}, p.hidden_at_step(auto, clicks, 1, 2)[0])

    def test_plan_steps_retains_empty_step_and_duration_floor(self):
        segs = [p.Segment('next'), p.Segment('text', '正文'), p.Segment('pause', pause=.4), p.Segment('next')]
        parts, durations, lead_out = p.plan_steps(segs, {1: 1.2}, .2, .3, .5, 5)
        self.assertEqual([.7, 1.6], durations[:2])
        self.assertAlmostEqual(5, sum(durations))
        self.assertEqual(2, sum(kind == 'silence' and dur == .5 for kind, _, dur, _ in parts))

    def test_word_boundary_alignment_and_pronunciation_display(self):
        words = [p.Word(0, .3, 'U'), p.Word(.3, .5, 'V'), p.Word(.5, .7, 'M'), p.Word(.9, 1.2, '讲解')]
        cues = p.align_cues(['UVM', '讲解'], ['U V M', '讲解'], words, 1.5)
        self.assertEqual('UVM', cues[0][2])
        self.assertEqual(0, cues[0][0])
        self.assertLessEqual(cues[0][1], cues[1][0])
        self.assertLessEqual(cues[-1][1], 1.5)

    def test_subtitle_balanced_splitting_and_srt_rounding(self):
        text = '这是一个比较长的中文讲解句子，用来检查字幕分行。另起一句！'
        cues = p.split_cues(text, 10)
        self.assertEqual(text, ''.join(cues))
        self.assertTrue(all(p.display_len(c) <= 10 for c in cues))
        self.assertEqual('01:00:00,000', p.fmt_srt_time(3599.9996))

    def test_dry_run_requires_no_render_tts_or_ffmpeg(self):
        with patch.object(p, 'render_deck', side_effect=AssertionError('render')), patch.object(p, 'make_backend', side_effect=AssertionError('tts')):
            result = p.run_pipeline(pptx=str(self.deck), build=str(self.base / 'review'), dry_run=True, max_slides=2)
        text = Path(result['review']).read_text(encoding='utf-8')
        self.assertTrue(result['dry_run'])
        self.assertIn('## 第 2 页', text)
        self.assertNotIn('## 第 3 页', text)

    def test_output_cannot_overwrite_source_or_intro(self):
        for output in [self.deck, self.base / 'intro.mp4']:
            if output != self.deck:
                output.write_bytes(b'keep')
            original = output.read_bytes()
            with self.assertRaises(ValueError):
                p.run_pipeline(pptx=str(self.deck), output=str(output), intro=str(self.base / 'intro.mp4') if output != self.deck else None, dry_run=True)
            self.assertEqual(original, output.read_bytes())

    def test_azure_rest_request_uses_phonemes_and_no_secret_in_signature(self):
        a = p.pipeline_args({'tts': 'azure', 'azure_key': 'PRIVATE-KEY', 'azure_region': 'eastasia'})
        backend = p.AzureTTS(a)
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b'RIFF-audio'
        with patch('urllib.request.urlopen', return_value=response) as urlopen:
            backend.synthesize(p.pron_ssml('重&庆 <', p.build_pron_patterns({'重&庆': {'phoneme': 'ch ong 2 q ing 4'}})), self.base / 'azure.wav')
        request = urlopen.call_args.args[0]
        self.assertEqual('https://eastasia.tts.speech.microsoft.com/cognitiveservices/v1', request.full_url)
        self.assertEqual('PRIVATE-KEY', request.get_header('Ocp-apim-subscription-key'))
        root = ET.fromstring(request.data)
        phoneme = root.find('.//{http://www.w3.org/2001/10/synthesis}phoneme')
        self.assertEqual('重&庆', phoneme.text)
        self.assertEqual('ch ong 2 q ing 4', phoneme.get('ph'))
        self.assertNotIn('PRIVATE-KEY', backend.signature)

    def test_openai_compatible_request_and_rate(self):
        a = p.pipeline_args({'tts': 'openai', 'tts_key': 'PRIVATE-KEY', 'tts_url': 'http://localhost:8000/v1', 'rate': '+10%'})
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b'mp3'
        with patch('urllib.request.urlopen', return_value=response) as urlopen:
            p.OpenAICompatTTS(a).synthesize('文本', self.base / 'openai.mp3')
        req = urlopen.call_args.args[0]
        self.assertEqual('http://localhost:8000/v1/audio/speech', req.full_url)
        body = json.loads(req.data)
        self.assertEqual(1.1, body['speed'])
        self.assertEqual('文本', body['input'])


if __name__ == '__main__':
    unittest.main()
