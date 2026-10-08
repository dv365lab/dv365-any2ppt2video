"""On-demand visual regression for the real PowerPoint + Edge verification videos.

Run: python -m tests.test_pipeline_actual_video
This never renders PowerPoint or requests TTS. It samples every existing step
at its midpoint and compares the slide region against that step's source PNG.
"""
import hashlib
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image, ImageChops, ImageStat

import ppt2video as p


def inspect_video(video, build, frame_dir, vertical):
    probe = json.loads(p.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0',
                             '-show_entries', 'stream=width,height,r_frame_rate', '-of', 'json', video]))
    stream = probe['streams'][0]
    width, height = stream['width'], stream['height']
    args = p.pipeline_args({'preset_vertical': vertical, 'size': (width, height)})
    args.size = (width, height)
    timeline = json.loads((build / 'timeline.json').read_text(encoding='utf-8'))
    results = []
    for entry in timeline:
        if entry.get('kind') != 'slide':
            continue
        for step in entry['steps']:
            timestamp = step['start'] + step['duration'] / 2
            stem = f'{video.stem}-slide{entry["slide"]:03d}-step{step["step"]:02d}'
            actual_path, reference_path = frame_dir / f'{stem}-actual.png', frame_dir / f'{stem}-reference.png'
            source = build / step['image']
            p.run(['ffmpeg', '-y', '-v', 'error', '-ss', f'{timestamp:.9f}', '-i', video,
                   '-frames:v', '1', '-update', '1', actual_path])
            p.run(['ffmpeg', '-y', '-v', 'error', '-i', source, '-vf',
                   p.layout_filter(args) + ',setsar=1,format=yuv420p', '-frames:v', '1', '-update', '1', reference_path])
            with Image.open(source) as original:
                sw, sh = original.size
            slot_h = int(height * .42) // 2 * 2 if vertical else height
            factor = min(width / sw, slot_h / sh)
            slide_w, slide_h = round(sw * factor), round(sh * factor)
            x = (width - slide_w) // 2
            y = round(height * .06) if vertical else (height - slide_h) // 2
            # Horizontal subtitles occupy the lower band. Compare the upper 78%
            # of the slide. Vertical captions are wholly outside the slide ROI.
            comparison_h = slide_h if vertical else min(slide_h, round(height * .78) - y)
            roi = (x, y, x + slide_w, y + comparison_h)
            with Image.open(actual_path) as actual_image, Image.open(reference_path) as ref_image:
                actual = actual_image.convert('RGB').crop(roi)
                reference = ref_image.convert('RGB').crop(roi)
                rms = ImageStat.Stat(ImageChops.difference(actual, reference)).rms
                mse = sum(value * value for value in rms) / 3
                actual_mean = sum(ImageStat.Stat(actual).mean) / 3
                reference_mean = sum(ImageStat.Stat(reference).mean) / 3
                black = sum(actual.convert('L').histogram()[:16]) / (actual.width * actual.height)
                ref_black = sum(reference.convert('L').histogram()[:16]) / (reference.width * reference.height)
            passed = mse <= 200 and black <= ref_black + .02
            results.append({'slide': entry['slide'], 'step': step['step'], 'at_seconds': round(timestamp, 6),
                            'source': str(source.resolve()), 'actual_frame': str(actual_path.resolve()),
                            'reference_frame': str(reference_path.resolve()), 'roi_xyxy': list(roi),
                            'mse': round(mse, 5), 'actual_mean_rgb': round(actual_mean, 5),
                            'reference_mean_rgb': round(reference_mean, 5),
                            'actual_black_fraction': round(black, 6), 'reference_black_fraction': round(ref_black, 6),
                            'passed': passed})
    return {'video': str(video.resolve()), 'sha256': hashlib.sha256(video.read_bytes()).hexdigest(),
            'size': [width, height], 'frame_rate': stream['r_frame_rate'], 'step_count': len(results),
            'max_mse': max(item['mse'] for item in results), 'passed': all(item['passed'] for item in results),
            'steps': results}


def main():
    root = Path(__file__).resolve().parents[1]
    verification = root / '.verification'
    frame_dir = verification / f'actual_frames_{uuid.uuid4().hex[:10]}'
    frame_dir.mkdir(parents=True)
    cases = [('sample_verified.mp4', 'real_build', False), ('vertical_verified.mp4', 'vertical_build', True)]
    results = [inspect_video(root / 'examples' / name, verification / build, frame_dir, vertical)
               for name, build, vertical in cases]
    report = {'created_utc': datetime.now(timezone.utc).isoformat(),
              'method': 'Every timeline step midpoint, fresh FFmpeg frame; slide ROI MSE against FFmpeg-scaled source PNG. Horizontal lower subtitle band excluded. No PowerPoint/TTS invocation.',
              'thresholds': {'max_mse': 200, 'max_excess_black_fraction': .02},
              'checked_steps': sum(case['step_count'] for case in results),
              'passed': all(case['passed'] for case in results), 'videos': results}
    path = verification / 'actual_video_checks.json'
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'report': str(path), 'passed': report['passed'], 'checked_steps': report['checked_steps'],
                      'videos': [{'video': case['video'], 'max_mse': case['max_mse'], 'passed': case['passed']} for case in results]},
                     ensure_ascii=False, indent=2))
    if not report['passed']:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
