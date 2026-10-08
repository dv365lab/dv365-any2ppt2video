"""Offline FFmpeg integration: only slide rendering and cloud TTS are replaced.

The PPT XML is still read/edited, real audio is synthesized by the local test
tone command, and encoding, subtitles, BGM, clips, chapters and frames are real.
"""
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw
from pptx import Presentation

import ppt2video as p
from tests.make_sample_pptx import make_sample


def render_fixture(pptx, img_dir, build, args):
    img_dir.mkdir(parents=True, exist_ok=True)
    images = []
    for i, slide in enumerate(Presentation(pptx).slides, 1):
        text = '\n'.join(shape.text for shape in slide.shapes if shape.has_text_frame)
        color = tuple(hashlib.sha256(text.encode()).digest()[:3])
        image = Image.new('RGB', (320, 180), color)
        ImageDraw.Draw(image).text((10, 10), f'Fixture page {i}', fill='white')
        path = img_dir / f'slide-{i:03d}.png'
        image.save(path)
        images.append(path)
    return images


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg required')
class PipelineE2E(unittest.TestCase):
    def test_complete_pipeline_clips_steps_cache_and_chapters(self):
        with tempfile.TemporaryDirectory(prefix='pipeline 中文 ') as td:
            base = Path(td)
            deck = make_sample(base / 'sample deck.pptx')
            intro, outro = base / 'intro.mp4', base / 'outro.mp4'
            for dest, color, duration in [(intro, 'red', '0.36'), (outro, 'blue', '0.48')]:
                p.run(['ffmpeg', '-y', '-v', 'error', '-f', 'lavfi', '-i', f'color={color}:s=160x90:r=25',
                       '-t', duration, '-c:v', 'libx264', '-pix_fmt', 'yuv420p', dest])
            bgm = base / 'music.wav'
            p.run(['ffmpeg', '-y', '-v', 'error', '-f', 'lavfi', '-i', 'sine=frequency=220:duration=1', bgm])
            template = base / 'command.txt'
            fake = Path(__file__).with_name('fake_tts.py').resolve()
            template.write_text(f'"{sys.executable}" "{fake}" --out "{{out}}" --text-file "{{text_file}}" --duration 0.24', encoding='utf-8-sig')
            config = dict(pptx=str(deck), output=str(base / 'film.mp4'), build=str(base / 'build'),
                          tts='cmd', tts_cmd='@' + str(template), tts_ext='wav', tts_workers=4,
                          intro=str(intro), outro=str(outro), bgm=str(bgm), subtitles=True,
                          size=(320, 180), preset='ultrafast', lead_in=.08, lead_out=.08, step_min_dur=.16)
            with patch.object(p, 'render_deck', side_effect=render_fixture):
                result = p.run_pipeline(config)
            timeline = json.loads(Path(result['timeline']).read_text(encoding='utf-8'))
            self.assertEqual(['intro'] + ['slide'] * 8 + ['outro'], [e['kind'] for e in timeline])
            pages = [e for e in timeline if e['kind'] == 'slide']
            self.assertEqual([1, 2, 3, 6, 7, 8, 9, 10], [e['slide'] for e in pages])
            self.assertEqual('off', pages[3]['avatar'])
            self.assertEqual('bl', pages[4]['avatar'])
            self.assertEqual(['tags', 'anim', 'paras'], [e['step_source'] for e in pages[-3:]])
            for page in pages[-3:]:
                self.assertEqual(3, len(page['steps']))
                digests = {hashlib.sha256((base / 'build' / step['image']).read_bytes()).hexdigest() for step in page['steps']}
                self.assertEqual(3, len(digests))
            self.assertAlmostEqual(.36, pages[0]['start'], places=3)
            for before, after in zip(timeline, timeline[1:]):
                self.assertAlmostEqual(before['start'] + before['duration'], after['start'], places=5)
            duration = p.probe_duration(Path(result['output']))
            self.assertLessEqual(abs(duration - result['duration']), .041)
            srt = Path(result['srt']).read_text(encoding='utf-8')
            self.assertIn('UVM', srt)
            self.assertNotIn('[avatar', srt)
            self.assertNotIn('U V M', srt)
            self.assertIn(p.fmt_srt_time(pages[0]['cues'][0][0]), srt)
            info = json.loads(p.run(['ffprobe', '-v', 'error', '-show_chapters', '-of', 'json', result['output']]))
            self.assertEqual(len(timeline), len(info['chapters']))
            covers = json.loads(Path(result['covers']).read_text(encoding='utf-8'))
            self.assertEqual(8, len(covers))
            self.assertTrue(all((base / 'build' / c['image']).is_file() for c in covers))
            cache = {f.name: f.stat().st_mtime_ns for f in (base / 'build' / 'tts_cache').glob('*.wav')}
            with patch.object(p, 'render_deck', side_effect=render_fixture), patch.object(p.CommandTTS, 'synthesize', side_effect=AssertionError('cache miss')):
                p.run_pipeline(config)
            self.assertEqual(cache, {f.name: f.stat().st_mtime_ns for f in (base / 'build' / 'tts_cache').glob('*.wav')})

    def test_vertical_layout_keeps_slide_top_and_brand_area_empty(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = root / 'solid.png'
            Image.new('RGB', (160, 90), 'red').save(source)
            a = p.pipeline_args({'preset_vertical': True})
            a.size = (180, 320)  # Same geometry at low test resolution.
            output = root / 'vertical.png'
            p.run(['ffmpeg', '-y', '-v', 'error', '-i', source, '-vf', p.layout_filter(a), '-frames:v', '1', '-update', '1', output])
            with Image.open(output) as frame:
                self.assertEqual((180, 320), frame.size)
                self.assertGreater(frame.getpixel((90, 60))[0], 200)
                self.assertEqual((0, 0, 0), frame.getpixel((90, 280)))

    def test_sixty_fps_preserves_each_single_frame_step(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            args = p.pipeline_args({'size': (64, 64), 'fps': 60, 'preset': 'ultrafast'})
            steps = []
            for i in range(8):
                Image.new('RGB', (64, 64), (i * 30, 0, 0)).save(root / f'{i}.png')
                steps.append({'image': f'{i}.png', 'duration': 1 / 60})
            p.write_silence(root / 'audio.wav', 8 / 60, False)
            output = root / 'film.mp4'
            p.compose([{'duration': 8 / 60, 'steps': steps, 'audio': 'audio.wav'}], root, output, args)
            raw = subprocess.run(['ffmpeg', '-v', 'error', '-i', str(output), '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'], check=True, capture_output=True).stdout
            colors = [raw[i] for i in range(0, len(raw), 64 * 64 * 3)]
            self.assertEqual(8, len(colors))
            self.assertEqual(8, len(set(colors)), colors)


if __name__ == '__main__':
    unittest.main()
