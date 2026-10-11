"""Raster inputs enter source extraction, asset collection, and the real GUI CLI."""
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

from authoring.sources import extract_source, extract_sources, SourceExtractionError
from authoring.assets import collect_assets
from desktop_gui import make_command, startup_file
from materials2video import build_parser, workflow_options
from authoring.workflow import run_workflow
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE


class ImageSourceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def image(self, suffix, color='white'):
        path=self.root/('source'+suffix)
        Image.new('RGB',(320,180),color).save(path)
        return path

    def test_common_formats_extract_ocr_and_original_assets_without_mutation(self):
        for suffix in ('.jpg','.jpeg','.png','.bmp','.webp','.gif','.tif','.tiff'):
            with self.subTest(suffix=suffix):
                path=self.image(suffix)
                before=hashlib.sha256(path.read_bytes()).hexdigest()
                with patch('authoring.sources._ocr_image',return_value='第一步：准备输入\n第二步：读取数据',create=True) as ocr:
                    document=extract_source(path,ocr=True)
                self.assertIn('第二步',document.text)
                self.assertEqual(document.metadata['image_frames'][0]['width'],320)
                ocr.assert_called_once()
                assets=collect_assets([document],self.root/suffix[1:]/'assets')
                self.assertEqual(len(assets),1)
                self.assertEqual(assets[0]['source_refs'],[document.sections[0].id])
                self.assertEqual((assets[0]['width'],assets[0]['height']),(320,180))
                self.assertIn(assets[0]['id'],document.sections[0].asset_ids)
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(),before)

    def test_multipage_tiff_keeps_text_and_asset_provenance_for_every_frame(self):
        path=self.root/'pages.tiff'
        first=Image.new('RGB',(320,180),'white')
        second=Image.new('RGB',(320,180),'blue')
        first.save(path,save_all=True,append_images=[second])
        with patch('authoring.sources._ocr_image',side_effect=['第一页事实','最后一页事实'],create=True):
            document=extract_source(path,ocr=True)
        self.assertEqual(len(document.sections),2)
        self.assertIn('最后一页事实',document.sections[-1].text)
        assets=collect_assets([document],self.root/'assets')
        self.assertEqual(len(assets),2)
        self.assertEqual([asset['source_refs'] for asset in assets],[[document.sections[0].id],[document.sections[1].id]])

    def test_bad_images_disabled_ocr_and_empty_recognition_fail_clearly(self):
        bad=self.root/'bad.png'
        bad.write_bytes(b'not an image')
        with self.assertRaisesRegex(SourceExtractionError,'图片|损坏'):
            extract_source(bad,ocr=True)
        path=self.image('.png')
        with self.assertRaisesRegex(SourceExtractionError,'OCR'):
            extract_source(path,ocr=False)
        with patch('authoring.sources._ocr_image',return_value=' ',create=True):
            with self.assertRaisesRegex(SourceExtractionError,'文字|文本'):
                extract_source(path,ocr=True)

    def test_pixel_limit_has_an_actionable_error(self):
        path=self.image('.png')
        with patch('authoring.assets.MAX_IMAGE_PIXELS',10):
            with self.assertRaisesRegex(SourceExtractionError,'像素'):
                extract_source(path,ocr=True)

    def test_exif_orientation_and_animated_gif_have_explicit_outcomes(self):
        path=self.root/'rotated.jpg'
        exif=Image.Exif()
        exif[274]=6
        Image.new('RGB',(320,180),'white').save(path,exif=exif)
        with patch('authoring.sources._ocr_image',return_value='旋转后的文字'):
            document=extract_source(path,ocr=True)
        assets=collect_assets([document],self.root/'rotated_assets')
        self.assertEqual((assets[0]['width'],assets[0]['height']),(180,320))
        animated=self.root/'animated.gif'
        Image.new('RGB',(320,180),'white').save(animated,save_all=True,
            append_images=[Image.new('RGB',(320,180),'blue')],duration=100,loop=0)
        with patch('authoring.sources._ocr_image',return_value='首帧文字') as ocr:
            document=extract_source(animated,ocr=True)
        ocr.assert_called_once()
        self.assertEqual(document.metadata['image_frame_count'],2)
        self.assertEqual(len(document.sections),1)
        self.assertTrue(any('首帧' in warning for warning in document.warnings))

    def test_images_use_materials_startup_and_cli_and_mix_with_text(self):
        image=self.image('.PNG')
        self.assertEqual(startup_file(image)[0],'materials')
        command=make_command('materials',{'input':str(image),'slides_mode':'auto','outline_detail':'详细教学'})
        options=workflow_options(build_parser().parse_args(command[3:]))
        self.assertEqual(options['sources'],[str(image)])
        self.assertTrue(options['ocr'])
        text=self.root/'notes.md'
        text.write_text('# 说明\n图中文字用于实验说明。',encoding='utf-8')
        with patch('authoring.sources._ocr_image',return_value='图片事实',create=True):
            documents=extract_sources([text,image],ocr=True)
        self.assertEqual(len(documents),2)
        self.assertIn('图片事实',documents[1].text)

    def test_image_source_runs_through_detailed_planning_ppt_and_notes(self):
        path=self.image('.png')
        text='第一步：准备输入\n输入在主机内存。\n第二步：读取数据\n请求与数据方向不同。'
        with patch('authoring.sources._ocr_image',return_value=text):
            document=extract_source(path,ocr=True)
        assets=collect_assets([document],self.root/'reference_assets')
        ref=document.sections[0].id
        units=[{'id':f'unit_{i}','title':title,'objective':title,'facts':[fact],'source_refs':[ref]}
               for i,(title,fact) in enumerate((('第一步：准备输入','输入在主机内存'),('第二步：读取数据','请求与数据方向不同')),1)]
        pages=[{'index':i,'title':unit['title'],'content_points':[unit['title']], 'slide_type':'content',
                'layout':'content','source_refs':[ref],'learning_unit_ids':[unit['id']],
                'visual_kind':'image' if i==1 else 'none','visual_goal':'解释本步信息'}
               for i,unit in enumerate(units,1)]
        content=[{**page,'subtitle':'','bullets':[] if i==0 else ['请求与数据方向不同'],'columns':[],
                  'visual':{'kind':'image','asset_id':assets[0]['id'],'caption':'输入资料原图','source_refs':[ref]}
                  if i==0 else {'kind':'none','caption':'本页只需文字'}} for i,page in enumerate(pages)]
        structure={'title':None,'type':'教程','sections':[], 'key_concepts':[],
                   'language':'zh-CN','complexity':'中等','key_data':[],'main_conclusions':[]}
        responses=[structure,{'learning_units':units},{'title':'图片输入课程','slides':pages},*content,
                   {'notes':'输入仍在主机内存中。','source_refs':[ref]},
                   {'notes':'读取时要分别看请求与数据的方向。','source_refs':[ref]}]
        def generate(client,system,prompt,validator, *, repair_prompt=None):
            return validator(responses.pop(0))
        with patch('authoring.sources._ocr_image',return_value=text), patch('authoring.llm.LLMClient.generate_json',generate):
            result=run_workflow([path],self.root/'image_course.pptx',template='clean',stage='ppt',
                work_dir=self.root/'work',slide_count=None,notes_words=None,progress=lambda _:None,
                llm_overrides={'provider':'openai','model':'image-contract','base_url':'https://example.invalid',
                               'api_key':'fixture'})
        deck=Presentation(result['pptx'])
        self.assertEqual(len(deck.slides),2)
        self.assertTrue(any(shape.shape_type==MSO_SHAPE_TYPE.PICTURE for shape in deck.slides[0].shapes))
        self.assertIn('主机内存',deck.slides[0].notes_slide.notes_text_frame.text)
        self.assertEqual(responses,[])


if __name__=='__main__':
    unittest.main()
