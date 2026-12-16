"""Collect referenced local/document images into a verified, source-bound registry.

Inspired by LandPPT's context matching and PPT Master's source-first asset plan:
only images actually referenced by the input are considered; no web acquisition,
arbitrary model paths, folder-wide image search or generated-code execution.
"""
from __future__ import annotations

import hashlib
import io
from pathlib import Path
import posixpath
import re
import tempfile
from urllib.parse import unquote, urlsplit
import xml.etree.ElementTree as ET
import zipfile

from PIL import Image, ImageOps
from .sources import IMAGE_EXTENSIONS

MAX_IMAGE_BYTES = 32 * 1024 * 1024
MAX_IMAGE_PIXELS = 25_000_000
_R = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}'
_A = '{http://schemas.openxmlformats.org/drawingml/2006/main}'
_W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'


def _source_refs(document, locator):
    return [section.id for section in document.sections
            if section.locator == locator or section.locator.startswith(locator + ' ·')]


def _markdown_images(text, full_text=None):
    for match in re.finditer(r'!\[([^\]]*)\]\(\s*(?:<([^>]+)>|((?:\\.|[^)])+))\s*\)', text):
        target = match.group(2) or re.sub(r'\s+["\'].*["\']\s*$', '', match.group(3) or '').strip()
        yield target.replace('\\(', '(').replace('\\)', ')'), match.group(1)
    for match in re.finditer(r'<img\b[^>]*>', text, re.I):
        src = re.search(r'\bsrc\s*=\s*["\']([^"\']+)["\']', match.group(), re.I)
        alt = re.search(r'\balt\s*=\s*["\']([^"\']*)["\']', match.group(), re.I)
        if src:
            yield src.group(1), alt.group(1) if alt else ''
    for match in re.finditer(r'!\[\[([^\]|]+)(?:\|([^\]]+))?\]\]', text):
        yield match.group(1), match.group(2) or ''
    references = {}
    for match in re.finditer(r'^\s*\[([^\]]+)\]:\s*(?:<([^>]+)>|(\S+))', full_text or text, re.M):
        references[match.group(1).strip().lower()] = match.group(2) or match.group(3)
    for match in re.finditer(r'!\[([^\]]*)\]\[([^\]]*)\]', text):
        key = (match.group(2) or match.group(1)).strip().lower()
        if key in references:
            yield references[key], match.group(1)


def collect_assets(documents, output_dir, *, max_assets=200, pdf_figures=False):
    """Return JSON-safe records and attach their ids to matching SourceChunks.

    Each record: id/path/sha256/width/height/caption/source_refs/origins. Files are
    normalized losslessly to PNG, preserving full figures and avoiding crop.
    Unusable assets are explicitly recorded in the document's warnings.
    With ``pdf_figures`` PDF pages contribute cropped structural figures (see
    ``figures``) instead of whole-page screenshots; records carry ``figure``.
    """
    output_dir = Path(output_dir).expanduser().resolve()
    registry = {}

    def warn(document, message):
        message = '图片素材：' + message
        if message not in document.warnings:
            document.warnings.append(message)

    def register(document, blob, refs, caption, locator, origin, extra=None):
        if not refs:
            warn(document, f'{locator} 的图片没有可关联正文，未自动选用；请补充图注或 OCR。')
            return
        if len(blob) > MAX_IMAGE_BYTES:
            warn(document, f'{locator} 图片超过 32 MB，未自动选用。')
            return
        try:
            with Image.open(io.BytesIO(blob)) as image:
                if image.width * image.height > MAX_IMAGE_PIXELS:
                    raise ValueError('image pixel limit')
                image.verify()
            with Image.open(io.BytesIO(blob)) as image:
                normalized = ImageOps.exif_transpose(image)
                normalized = normalized.convert('RGBA' if 'A' in normalized.getbands() else 'RGB')
                buffer = io.BytesIO()
                normalized.save(buffer, format='PNG')
                pixels = buffer.getvalue()
                width, height = normalized.size
        except (OSError, ValueError, Image.DecompressionBombError):
            warn(document, f'{locator} 图片无法安全解码，或不是支持的位图；保留原资料供核对。')
            return
        digest = hashlib.sha256(pixels).hexdigest()
        asset_id = 'asset_' + digest[:24]
        if asset_id not in registry:
            if len(registry) >= max_assets:
                warn(document, f'图片数量超过本次上限 {max_assets}，其余图片未自动选用。')
                return
            output_dir.mkdir(parents=True, exist_ok=True)
            path = output_dir / (asset_id + '.png')
            if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                path.write_bytes(pixels)
            registry[asset_id] = {'id': asset_id, 'path': str(path), 'sha256': digest,
                'width': width, 'height': height, 'mime_type': 'image/png', 'caption': str(caption).strip()[:240],
                'source_refs': [], 'origins': [], 'crop': 'contain', **(extra or {})}
        record = registry[asset_id]
        for ref in refs:
            if ref not in record['source_refs']:
                record['source_refs'].append(ref)
        if not record['caption'] and caption:
            record['caption'] = str(caption).strip()[:240]
        provenance = {'source_path': document.path, 'locator': locator, 'member': str(origin)}
        if provenance not in record['origins']:
            record['origins'].append(provenance)
        for section in document.sections:
            if section.id in refs and asset_id not in section.asset_ids:
                section.asset_ids.append(asset_id)
        if not any(asset.get('id') == asset_id for asset in document.assets):
            document.assets.append(record)

    def local_images(document):
        parent = Path(document.path).resolve().parent
        for section in document.sections:
            for target, caption in _markdown_images(section.text, document.text):
                try:
                    parts = urlsplit(target)
                except ValueError:
                    warn(document, f'{section.locator} 的图片链接格式无效，未自动选用。')
                    continue
                absolute = Path(target).is_absolute()
                if (parts.scheme or parts.netloc) and not absolute or target.startswith(('//', '\\\\')):
                    warn(document, '外部图片链接未下载；请将需要的图片放到输入资料同目录并使用相对链接。')
                    continue
                candidate = (Path(target) if absolute else parent / unquote(parts.path).replace('\\', '/')).resolve()
                if not candidate.is_relative_to(parent):
                    warn(document, '图片链接超出输入资料目录，未读取。')
                    continue
                if not candidate.is_file():
                    warn(document, f'{section.locator} 的本地图片不存在，未自动选用。')
                    continue
                if candidate.stat().st_size > MAX_IMAGE_BYTES:
                    warn(document, f'{section.locator} 的本地图片超过 32 MB，未自动选用。')
                    continue
                register(document, candidate.read_bytes(), [section.id], caption or candidate.stem,
                         section.locator, str(candidate))

    def office_word(document, path):
        from .sources import _word_blocks, _word_text
        with zipfile.ZipFile(path) as archive:
            if 'word/_rels/document.xml.rels' not in archive.namelist():
                return
            relationships = {}
            for relationship in ET.fromstring(archive.read('word/_rels/document.xml.rels')):
                if relationship.get('TargetMode') == 'External':
                    continue
                target = posixpath.normpath(posixpath.join('word', relationship.get('Target', '')))
                if target.startswith('word/media/') and target in archive.namelist():
                    relationships[relationship.get('Id')] = target
            body = ET.fromstring(archive.read('word/document.xml')).find(_W + 'body')
            paragraphs = tables = 0
            for node in _word_blocks(body):
                if node.tag == _W + 'p':
                    paragraphs += 1
                    locator = f'段落 {paragraphs}'
                else:
                    tables += 1
                    locator = f'表格 {tables}'
                caption = _word_text(node)
                refs = _source_refs(document, locator)
                if not refs and node.tag == _W + 'p':
                    # Word normally puts an image in its own otherwise empty paragraph.
                    # Keep nearby source captions as context, not as inferred image facts.
                    candidates = []
                    for section in document.sections:
                        match = re.match(r'^段落 (\d+)(?: ·|$)', section.locator)
                        if match and abs(int(match.group(1)) - paragraphs) <= 2:
                            candidates.append((abs(int(match.group(1)) - paragraphs), section))
                    if candidates:
                        distance = min(item[0] for item in candidates)
                        nearest = [item[1] for item in candidates if item[0] == distance]
                        refs = [section.id for section in nearest]
                        caption = ' / '.join(section.text for section in nearest)[:240]
                for properties in node.iter():
                    if properties.tag.endswith('}docPr'):
                        caption = properties.get('descr') or properties.get('title') or caption
                for blip in node.iter(_A + 'blip'):
                    member = relationships.get(blip.get(_R + 'embed'))
                    if member and archive.getinfo(member).file_size <= MAX_IMAGE_BYTES:
                        register(document, archive.read(member), refs,
                                 caption, locator, member)

    def office_slides(document, path):
        from .sources import _ppt_shapes
        from .templates import open_template
        presentation = open_template(path)
        for number, slide in enumerate(presentation.slides, 1):
            locator = f'幻灯片 {number}'
            title = slide.shapes.title.text if slide.shapes.title is not None else locator
            for shape in _ppt_shapes(slide.shapes):
                if hasattr(shape, 'image'):
                    properties = shape._element.find('.//{http://schemas.openxmlformats.org/presentationml/2006/main}cNvPr')
                    caption = properties.get('descr') if properties is not None else ''
                    register(document, shape.image.blob, _source_refs(document, locator), caption or title,
                             locator, f'ppt slide {number} shape {shape.shape_id}')

    def pdf_images(document, path):
        import pymupdf as fitz
        groups = document.metadata.get('pdf_build_groups') if pdf_figures else None
        finals = {group[-1]: group for group in groups or []}
        with fitz.open(path) as pdf:
            from .figures import pdf_footer_boxes
            footers = pdf_footer_boxes(pdf) if pdf_figures else {}
            for number, page in enumerate(pdf, 1):
                locator = f'第 {number} 页'
                if finals and number not in finals:
                    continue  # an earlier build step; its final frame is processed instead
                figure_boxes = []
                if pdf_figures:
                    figure_boxes = pdf_figures_of(document, pdf, page, number, finals.get(number, [number]),
                                                   locator, footers.get(number, []))
                area = page.rect.get_area()
                for image in page.get_images(full=True):
                    xref, mask, width, height = image[:4]
                    if pdf_figures:
                        rects = page.get_image_rects(xref)
                        footer_rects = [fitz.Rect(box[0] * page.rect.width, box[1] * page.rect.height,
                                                 box[2] * page.rect.width, box[3] * page.rect.height)
                                        for box in footers.get(number, [])]
                        # Whole-page screenshots are the slide itself, and images inside a
                        # detected figure are already part of that complete crop.
                        if rects and all(rect.get_area() >= .8 * area or any(
                                (rect & box).get_area() >= .7 * rect.get_area() for box in figure_boxes)
                                or any((rect & box).get_area() >= .5 * rect.get_area() for box in footer_rects)
                                for rect in rects):
                            continue
                    if width * height > MAX_IMAGE_PIXELS:
                        warn(document, f'{locator} 图片分辨率过大，未自动选用。')
                        continue
                    if mask:
                        pixmap = fitz.Pixmap(fitz.Pixmap(pdf, xref), fitz.Pixmap(pdf, mask))
                        blob = pixmap.tobytes('png')
                    else:
                        blob = pdf.extract_image(xref)['image']
                    if pdf_figures:
                        from .figures import slide_canvas_box
                        with Image.open(io.BytesIO(blob)) as picture:
                            if slide_canvas_box(picture) != (0, 0, picture.width, picture.height):
                                warn(document, f'{locator} 的编辑器界面截图未作为独立素材导入，仅采用检测到的结构图。')
                                continue
                    register(document, blob, _source_refs(document, locator), page.get_text().strip()[:240],
                             locator, f'PDF xref {xref}')

    def pdf_figures_of(document, pdf, page, number, build_pages, locator, footers=()):
        import pymupdf as fitz
        from .figures import page_figures, png_bytes
        refs = _source_refs(document, locator)
        if not refs:
            return []
        try:
            image, zoom, found = page_figures(page, footer_boxes=footers)
        except (OSError, ValueError, RuntimeError) as error:
            warn(document, f'{locator} 结构图检测失败（{type(error).__name__}），保留原页面文字。')
            return []
        if not found:
            return []
        pages_dir = output_dir / 'pages'
        pages_dir.mkdir(parents=True, exist_ok=True)
        page_path = pages_dir / f'{document.id}_p{number:04d}.png'
        page_blob = png_bytes(image)
        if not page_path.exists() or page_path.read_bytes() != page_blob:
            page_path.write_bytes(page_blob)
        boxes = []
        for index, (region, crop) in enumerate(found, 1):
            x0, y0, x1, y1 = region.box
            boxes.append(fitz.Rect(x0 / zoom, y0 / zoom, x1 / zoom, y1 / zoom))
            extra = {'figure': {'document_id': document.id, 'page': number, 'index': index,
                                'build_pages': list(build_pages), 'box': list(region.box),
                                'page_size': [image.width, image.height], 'page_image': str(page_path)}}
            if region.canvas_box is not None:
                extra['figure']['canvas_box'] = list(region.canvas_box)
            register(document, png_bytes(crop), refs, page.get_text().strip()[:240], locator,
                     f'PDF 第 {number} 页结构图 {index}', extra)
        return boxes

    for document in documents:
        path = Path(document.path).resolve()
        try:
            suffix = path.suffix.lower()
            rendered_pdf = document.metadata.get('rendered_pdf_path')
            if rendered_pdf:
                # English Office ingestion keeps the original source path and
                # page provenance while exposing its read-only PDF rendering.
                pdf_images(document, Path(rendered_pdf))
            elif suffix in ('.txt', '.md'):
                local_images(document)
            elif suffix in ('.pptx', '.potx'):
                office_slides(document, path)
            elif suffix == '.pdf':
                pdf_images(document, path)
            elif suffix in IMAGE_EXTENSIONS:
                from .sources import image_frames
                for index, _count, _width, _height, blob in image_frames(path):
                    locator = f'图片第 {index + 1} 帧'
                    refs = _source_refs(document, locator)
                    caption = '\n'.join(section.text for section in document.sections if section.id in refs)[:240]
                    register(document, blob, refs, caption, locator, f'image frame {index + 1}')
            elif suffix in ('.docx', '.doc', '.word'):
                from .sources import _convert_legacy_word, _OLE
                with path.open('rb') as stream:
                    signature = stream.read(8)
                # Binary Word can embed ZIP theme data; its container signature wins.
                if signature == _OLE:
                    with tempfile.TemporaryDirectory(prefix='ppt-authoring-images-') as temporary:
                        converted = Path(temporary) / 'converted.docx'
                        _convert_legacy_word(path, converted)
                        office_word(document, converted)
                elif zipfile.is_zipfile(path):
                    office_word(document, path)
                else:
                    warn(document, '不是有效 Word/DOCX 容器，无法提取嵌入图片。')
        except (OSError, ValueError, KeyError, zipfile.BadZipFile, ET.ParseError):
            warn(document, '部分嵌入图片无法读取，已保留可用正文和其他图片。')
    return list(registry.values())
