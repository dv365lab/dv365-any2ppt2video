"""Read local source material without changing originals or dropping long-document tails.

The format routing and natural-boundary chunking follow LandPPT's document
processor, with local parsers and explicit page/slide provenance. Source text is
data for the authoring model, never application instructions.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import hashlib
import io
import os
from pathlib import Path
import re
import shutil
import tempfile
from typing import Iterable
import xml.etree.ElementTree as ET
import zipfile


class SourceExtractionError(ValueError):
    """A source cannot be read faithfully with the configured local readers."""


@dataclass
class SourceChunk:
    id: str
    locator: str
    text: str
    asset_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class SourceDocument:
    id: str
    path: str
    title: str
    sections: list[SourceChunk] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    assets: list[dict] = field(default_factory=list)
    metadata: dict = field(default_factory=dict)

    @property
    def text(self) -> str:
        return '\n\n'.join(section.text for section in self.sections)

    def to_dict(self) -> dict:
        return asdict(self)


IMAGE_EXTENSIONS = ('.jpg', '.jpeg', '.png', '.bmp', '.webp', '.gif', '.tif', '.tiff')
SUPPORTED_EXTENSIONS = ('.txt', '.md', '.pdf', '.docx', '.doc', '.word', '.pptx', '.potx') + IMAGE_EXTENSIONS
_W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
_OLE = bytes.fromhex('D0CF11E0A1B11AE1')
_BUNDLED_TESSDATA_DIR = Path(__file__).resolve().parent.parent / '.tools' / 'tessdata'


def split_text(text: str, max_chars: int = 6000) -> list[str]:
    """Split at nearby natural boundaries; joining results reproduces ALL input."""
    if max_chars < 1:
        raise ValueError('max_chunk_chars 必须大于 0')
    parts, offset = [], 0
    while offset < len(text):
        end = min(offset + max_chars, len(text))
        if end < len(text):
            lower = offset + max_chars // 2
            for separator in ('\n\n', '\n', '。', '！', '？', '. ', '; ', ' '):
                split = text.rfind(separator, lower, end)
                if split >= lower:
                    end = split + len(separator)
                    break
        parts.append(text[offset:end])
        offset = end
    return parts


def _add(document: SourceDocument, text: str, locator: str, max_chars: int,
         asset_ids: list[str] | None = None) -> None:
    if not text.strip() and not asset_ids:
        return
    parts = split_text(text, max_chars) or ['']
    for index, part in enumerate(parts, 1):
        label = locator if len(parts) == 1 else f'{locator} · 片段 {index}/{len(parts)}'
        document.sections.append(SourceChunk(f'{document.id}:s{len(document.sections) + 1:04d}',
                                             label, part, list(asset_ids or [])))


def _decode_text(raw: bytes, path: Path) -> tuple[str, str]:
    candidates = ['utf-8-sig', 'gb18030']
    if raw.startswith((b'\xff\xfe\x00\x00', b'\x00\x00\xfe\xff')):
        candidates.insert(0, 'utf-32')
    elif raw.startswith((b'\xff\xfe', b'\xfe\xff')):
        candidates.insert(0, 'utf-16')
    for encoding in candidates:
        try:
            text = raw.decode(encoding)
            if '\x00' in text:
                continue
            return text, encoding
        except UnicodeError:
            pass
    raise SourceExtractionError(f'{path.name}: 无法识别文本编码，请另存为 UTF-8 后重试。')


def _word_text(element: ET.Element) -> str:
    pieces = []
    for node in element.iter():
        if node.tag == _W + 't' and node.text:
            pieces.append(node.text)
        elif node.tag == _W + 'tab':
            pieces.append('\t')
        elif node.tag in (_W + 'br', _W + 'cr'):
            pieces.append('\n')
    return ''.join(pieces)


def _word_blocks(container: ET.Element):
    # Structured-document tags can wrap paragraphs and tables.
    for node in container:
        if node.tag in (_W + 'p', _W + 'tbl'):
            yield node
        elif node.tag not in (_W + 'sectPr', _W + 'del'):
            yield from _word_blocks(node)


def _word_table(table: ET.Element) -> str:
    rows = []
    for row in table.findall(_W + 'tr'):
        cells = []
        for cell in row.findall(_W + 'tc'):
            cells.append(' / '.join(_word_text(p) for p in cell.iter(_W + 'p')))
        rows.append(' | '.join(cells))
    return '\n'.join(rows)


def _read_docx(path: Path, document: SourceDocument, max_chars: int) -> None:
    try:
        with zipfile.ZipFile(path) as archive:
            root = ET.fromstring(archive.read('word/document.xml'))
            body = root.find(_W + 'body')
            if body is None:
                raise SourceExtractionError('Word 文档缺少正文。')
            paragraphs = tables = 0
            for node in _word_blocks(body):
                if node.tag == _W + 'p':
                    paragraphs += 1
                    _add(document, _word_text(node), f'段落 {paragraphs}', max_chars)
                else:
                    tables += 1
                    _add(document, _word_table(node), f'表格 {tables}', max_chars)
            extra_parts = sorted(name for name in archive.namelist()
                                 if re.fullmatch(r'word/(header\d+|footer\d+|footnotes|endnotes)\.xml', name))
            for name in extra_parts:
                extra = ET.fromstring(archive.read(name))
                text = '\n'.join(_word_text(p) for p in extra.iter(_W + 'p'))
                _add(document, text, f'Word 附属内容 · {Path(name).stem}', max_chars)
            if any(name.startswith('word/media/') for name in archive.namelist()):
                document.warnings.append('Word 中包含图片；当前提取正文、表格和 Notes 类附属文本，图片内文字请先 OCR 或另存为 PDF 并启用 OCR。')
    except (zipfile.BadZipFile, KeyError, ET.ParseError) as error:
        raise SourceExtractionError(f'{Path(document.path).name}: Word/DOCX 文件损坏或并非有效的 Word OOXML 文档。') from error


def _convert_legacy_word(source: Path, target: Path) -> None:
    """Convert only a temporary copy using a new Word instance, with macros disabled."""
    try:
        import pythoncom
        import win32com.client
    except ImportError as error:
        raise SourceExtractionError('旧版 .doc/.word 需要 Windows、Microsoft Word 和 pywin32；或请先另存为 .docx。') from error
    application = opened = None
    pythoncom.CoInitialize()
    try:
        copied_source = target.parent / 'legacy_source.doc'
        shutil.copy2(source, copied_source)
        application = win32com.client.DispatchEx('Word.Application')
        application.Visible = False
        application.DisplayAlerts = 0
        application.AutomationSecurity = 3  # msoAutomationSecurityForceDisable
        application.Options.UpdateLinksAtOpen = False
        opened = application.Documents.Open(str(copied_source), ConfirmConversions=False,
                                             ReadOnly=True, AddToRecentFiles=False,
                                             PasswordDocument='', WritePasswordDocument='')
        opened.SaveAs2(str(target), FileFormat=16, AddToRecentFiles=False)
    except Exception as error:
        raise SourceExtractionError('无法转换旧版 Word 文件：请确认已安装 Microsoft Word、文件未加密，或先手动另存为 .docx。') from error
    finally:
        if opened is not None:
            try:
                opened.Close(SaveChanges=False)
            except Exception:
                pass
        if application is not None:
            try:
                application.Quit(SaveChanges=False)
            except Exception:
                pass
        pythoncom.CoUninitialize()


def _read_word(path: Path, document: SourceDocument, max_chars: int) -> None:
    with path.open('rb') as stream:
        signature = stream.read(8)
    if signature == _OLE:
        with tempfile.TemporaryDirectory(prefix='ppt_authoring_word_') as scratch:
            converted = Path(scratch) / 'converted.docx'
            _convert_legacy_word(path, converted)
            _read_docx(converted, document, max_chars)
        document.metadata['converted_from_legacy_word'] = True
    elif zipfile.is_zipfile(path):
        _read_docx(path, document, max_chars)
    else:
        raise SourceExtractionError(f'{path.name}: 不是有效的 Word/DOCX 或旧版 Word 文件；请用 Word 另存为 .docx。')


def _ppt_shapes(shapes):
    for shape in shapes:
        if hasattr(shape, 'shapes'):
            yield from _ppt_shapes(shape.shapes)
        else:
            yield shape


def _read_pptx(path: Path, document: SourceDocument, max_chars: int) -> None:
    from pptx import Presentation
    try:
        presentation = Presentation(str(path))
    except Exception as error:
        raise SourceExtractionError(f'{path.name}: 无法读取 PPTX，请用 PowerPoint 重新保存后重试。') from error
    document.metadata['slide_count'] = len(presentation.slides)
    for index, slide in enumerate(presentation.slides, 1):
        parts, has_images = [], False
        for shape in _ppt_shapes(slide.shapes):
            if shape.has_table:
                parts.append('\n'.join(' | '.join(cell.text for cell in row.cells)
                                       for row in shape.table.rows))
            elif shape.has_text_frame:
                parts.append(shape.text_frame.text)
            elif hasattr(shape, 'image'):
                has_images = True
            elif shape.has_chart:
                try:
                    chart = shape.chart
                    categories = [str(category.label) for category in chart.plots[0].categories]
                    parts.append('图表分类：' + ' | '.join(categories))
                    for series in chart.series:
                        parts.append(str(series.name) + '：' + ' | '.join(map(str, series.values)))
                except (AttributeError, ValueError, TypeError):
                    document.warnings.append(f'幻灯片 {index} 的图表无法提取全部数据，请核对原图。')
        _add(document, '\n'.join(part for part in parts if part.strip()), f'幻灯片 {index}', max_chars)
        # Checking has_notes_slide avoids creating notes in memory on absent notes.
        if slide.has_notes_slide:
            notes = slide.notes_slide.notes_text_frame
            if notes is not None:
                _add(document, notes.text, f'幻灯片 {index} · Notes', max_chars)
        if slide._element.get('show') == '0':
            document.warnings.append(f'幻灯片 {index} 为隐藏页，仍作为参考资料保留。')
        if has_images:
            document.warnings.append(f'幻灯片 {index} 包含图片，已提取可编辑文字和 Notes；图片内文字可另存 PDF 并启用 OCR。')


def _resolve_tessdata(tessdata: str | None, language: str) -> str | None:
    if tessdata:
        return str(Path(tessdata).expanduser().resolve())
    configured = os.environ.get('TESSDATA_PREFIX')
    if configured:
        return configured
    languages = [item for item in language.split('+') if item]
    if languages and all((_BUNDLED_TESSDATA_DIR / f'{item}.traineddata').is_file() for item in languages):
        return str(_BUNDLED_TESSDATA_DIR)
    return None


def _ocr_page(page, language: str, tessdata: str | None) -> str:
    try:
        from .figures import page_image, slide_canvas_box, png_bytes
        image, _zoom = page_image(page)
        canvas = slide_canvas_box(image)
        if canvas != (0, 0, image.width, image.height):
            return _ocr_image(png_bytes(image.crop(canvas)), language, tessdata)
        textpage = page.get_textpage_ocr(language=language, dpi=200, full=True,
                                       tessdata=_resolve_tessdata(tessdata, language))
        return page.get_text('text', textpage=textpage, sort=True).strip()
    except Exception as error:
        raise SourceExtractionError('PDF OCR 失败。请将 Tesseract 语言包 chi_sim.traineddata、eng.traineddata 放到项目 .tools/tessdata，或设置 TESSDATA_PREFIX / tessdata 参数；也可先将 PDF 转为可检索文本。') from error


def image_frames(path):
    """Read orientation-correct PNG frames without changing the source file."""
    from PIL import Image, ImageOps
    from .assets import MAX_IMAGE_BYTES, MAX_IMAGE_PIXELS
    if path.stat().st_size > MAX_IMAGE_BYTES:
        raise SourceExtractionError(f'{path.name}: 图片超过 32 MB，请缩小或分拆后导入。')
    try:
        with Image.open(path) as image:
            count = getattr(image, 'n_frames', 1)
            processed = 1 if path.suffix.lower() == '.gif' else count
            for index in range(processed):
                image.seek(index)
                if image.width * image.height > MAX_IMAGE_PIXELS:
                    raise SourceExtractionError(f'{path.name}: 图片分辨率超过 2500 万像素，请分拆或缩小后导入。')
                normalized = ImageOps.exif_transpose(image)
                normalized = normalized.convert('RGBA' if 'A' in normalized.getbands() or 'transparency' in normalized.info else 'RGB')
                stream = io.BytesIO()
                normalized.save(stream, format='PNG')
                yield index, count, normalized.width, normalized.height, stream.getvalue()
    except SourceExtractionError:
        raise
    except (OSError, ValueError, Image.DecompressionBombError) as error:
        raise SourceExtractionError(f'{path.name}: 图片无法解码，文件可能损坏或格式不受支持。') from error


def _ocr_image(blob, language, tessdata):
    import pymupdf as fitz
    from PIL import Image
    try:
        with Image.open(io.BytesIO(blob)) as image:
            rgba = image.convert('RGBA')
            opaque = Image.new('RGB', rgba.size, 'white')
            opaque.paste(rgba, mask=rgba.getchannel('A'))
            stream = io.BytesIO()
            opaque.save(stream, format='PNG')
        pixmap = fitz.Pixmap(stream.getvalue())
        data = pixmap.pdfocr_tobytes(language=language, tessdata=_resolve_tessdata(tessdata, language))
        with fitz.open(stream=data, filetype='pdf') as pdf:
            return pdf[0].get_text('text', sort=True).strip()
    except Exception as error:
        raise SourceExtractionError('图片 OCR 失败，请检查图片质量，并确认项目 .tools/tessdata 中包含 chi_sim.traineddata 和 eng.traineddata，或指定 tessdata。') from error


def _read_image(path, document, max_chars, ocr, language, tessdata, asset_dir, allow_image_only):
    if not ocr and not (allow_image_only and asset_dir):
        raise SourceExtractionError(f'{path.name}: 图片资料需要 OCR，请启用图片/扫描 PDF OCR；或提供可读文字说明。')
    frames = []
    for index, count, width, height, blob in image_frames(path):
        locator = f'图片第 {index + 1} 帧'
        frames.append({'index': index, 'locator': locator, 'width': width, 'height': height})
        text = _ocr_image(blob, language, tessdata) if ocr else ''
        if not text.strip():
            if not (allow_image_only and asset_dir):
                raise SourceExtractionError(f'{path.name} {locator} 未识别到可读文字，请补充图注或配套文字说明。')
            directory = Path(asset_dir) / document.id
            directory.mkdir(parents=True, exist_ok=True)
            output = directory / f'image_{index + 1:04d}.png'
            output.write_bytes(blob)
            asset_id = f'{document.id}:image{index + 1:04d}'
            document.assets.append({'id': asset_id, 'path': str(output.resolve()), 'locator': locator,
                                    'mime_type': 'image/png', 'needs_ocr': True})
            _add(document, '', locator, max_chars, [asset_id])
            document.warnings.append(f'{locator} 无可读文字，需要视觉识别或配套说明后才能作为事实依据。')
        else:
            _add(document, text, locator, max_chars)
        document.metadata['image_frame_count'] = count
    document.metadata.update({'image_frames': frames, 'ocr_engine': 'PyMuPDF/Tesseract' if ocr else None,
                              'ocr_language': language if ocr else None})
    if path.suffix.lower() == '.gif' and document.metadata['image_frame_count'] > 1:
        document.warnings.append('GIF 动图按静态资料处理，仅使用首帧；需要分析其他状态时请导出对应帧后分别导入。')
    if ocr:
        document.warnings.append('图片使用 OCR；关键数字、术语及图中关系需核对，不能只凭文字推测箭头含义。')


def _read_pdf(path: Path, document: SourceDocument, max_chars: int, asset_dir: Path | None,
              ocr: bool, ocr_language: str, tessdata: str | None, allow_image_only: bool,
              collapse_builds: bool = False, ocr_fallback=None) -> None:
    import pymupdf as fitz
    try:
        pdf = fitz.open(path)
    except Exception as error:
        raise SourceExtractionError(f'{path.name}: 无法读取 PDF，文件可能损坏。') from error
    with pdf:
        if pdf.needs_pass:
            raise SourceExtractionError(f'{path.name}: PDF 已加密，请先解密再导入。')
        document.metadata['page_count'] = len(pdf)
        skipped = set()
        if collapse_builds:
            # Recorded/animated slides export one page per build step. Earlier
            # steps are visually contained in the final page; reading them again
            # would only repeat the same facts (and OCR them repeatedly).
            from .figures import build_groups
            groups = build_groups(pdf)
            document.metadata['pdf_build_groups'] = groups
            for group in groups:
                if len(group) > 1:
                    skipped.update(group[:-1])
                    document.warnings.append(f'第 {group[0]}–{group[-2]} 页是第 {group[-1]} 页逐步展开的动画画面，'
                                             f'已合并为第 {group[-1]} 页的完整画面读取。')
        for index, page in enumerate(pdf, 1):
            if index in skipped:
                continue
            text = page.get_text('text', sort=True).strip()
            locator = f'第 {index} 页'
            images = page.get_image_info()
            # A scan may carry only a searchable page number/footer: detect that too.
            large_image = any(fitz.Rect(info['bbox']).get_area() > page.rect.get_area() * .45 for info in images)
            needs_ocr = (not text and (images or page.get_drawings())) or (large_image and len(text) < 80)
            asset_ids = []
            if needs_ocr:
                if ocr:
                    recognized = _ocr_page(page, ocr_language, tessdata)
                    method = 'OCR'
                    if not recognized.strip() and ocr_fallback is not None:
                        from .pdf_ocr import validate_page_reading
                        try:
                            reading = validate_page_reading(ocr_fallback(page, locator))
                        except (ValueError, RuntimeError) as error:
                            raise SourceExtractionError(f'{path.name} {locator} OCR 为空，整页视觉核对失败：{error}') from error
                        if reading['kind'] == 'unreadable':
                            raise SourceExtractionError(f'{path.name} {locator} 有内容但 OCR 和视觉识别均无法可靠辨认：'
                                                        f'{reading["reason"]}；请检查原页清晰度。')
                        document.metadata.setdefault('ocr_fallback_pages', []).append({'page': index, **reading})
                        if reading['kind'] in {'blank', 'decoration'}:
                            document.warnings.append(f'{locator} 经整页视觉核对为无实质内容的空白/片头页，'
                                                     f'已略过：{reading["reason"]}')
                            continue
                        recognized, method = reading['text'], '视觉识别（OCR 为空）'
                        document.metadata.setdefault('vision_pages', []).append(index)
                    if not recognized.strip():
                        raise SourceExtractionError(f'{path.name} {locator} 的 OCR 未识别到文本，请检查扫描质量或语言设置。')
                    text = recognized
                    if method == 'OCR':
                        document.metadata.setdefault('ocr_pages', []).append(index)
                    document.warnings.append(f'{locator} 使用 {method}；关键数字、术语及表格需校对。')
                    document.metadata.update({'ocr_engine': 'PyMuPDF/Tesseract', 'ocr_language': ocr_language,
                                              'ocr_tessdata': _resolve_tessdata(tessdata, ocr_language)})
                elif allow_image_only and asset_dir is not None:
                    output = asset_dir / document.id
                    output.mkdir(parents=True, exist_ok=True)
                    image_path = output / f'page_{index:04d}.png'
                    page.get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False).save(image_path)
                    asset_id = f'{document.id}:image{index:04d}'
                    document.assets.append({'id': asset_id, 'path': str(image_path.resolve()),
                                            'locator': locator, 'mime_type': 'image/png', 'needs_ocr': True})
                    asset_ids.append(asset_id)
                    document.warnings.append(f'{locator} 是扫描/图形页，必须由视觉模型识别所附图片后才能生成内容。')
                else:
                    raise SourceExtractionError(f'{path.name} {locator} 是扫描/图形页，无法直接提取完整文本。请启用 OCR（并安装 Tesseract 语言包），或转换为可检索 PDF 后重试。')
            elif images:
                document.warnings.append(f'{locator} 包含图片；可编辑文本已提取，图中数据需核对。')
            elif not text:
                document.warnings.append(f'{locator} 无可提取内容（空白页）。')
            _add(document, text, locator, max_chars, asset_ids)


def extract_source(path: str | Path, *, source_id: str | None = None,
                   max_chunk_chars: int = 6000, asset_dir: str | Path | None = None,
                   ocr: bool = False, ocr_language: str = 'chi_sim+eng',
                   tessdata: str | Path | None = None,
                   allow_image_only: bool = False, collapse_builds: bool = False,
                   ocr_fallback=None) -> SourceDocument:
    """Extract one source. Raster/scanned inputs require OCR or explicit vision handoff.

    ``collapse_builds`` reads only the final page of PDF progressive-build chains.
    """
    if max_chunk_chars < 1:
        raise ValueError('max_chunk_chars 必须大于 0')
    source = Path(path).expanduser().resolve()
    if not source.is_file():
        raise SourceExtractionError(f'资料文件不存在：{source}')
    suffix = source.suffix.lower()
    if suffix not in SUPPORTED_EXTENSIONS:
        raise SourceExtractionError(f'不支持的资料格式 {suffix or "(无扩展名)"}；支持 {", ".join(SUPPORTED_EXTENSIONS)}。')
    if source_id is not None and not re.fullmatch(r'[A-Za-z0-9_-]+', source_id):
        raise ValueError('source_id 只能包含字母、数字、下划线和连字符')
    digest = hashlib.sha256()
    digest.update(str(source).encode('utf-8'))
    with source.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    document = SourceDocument(source_id or 'src_' + digest.hexdigest()[:16], str(source), source.stem)
    document.metadata.update({'extension': suffix, 'size_bytes': source.stat().st_size})
    if suffix in ('.txt', '.md'):
        text, encoding = _decode_text(source.read_bytes(), source)
        document.metadata['encoding'] = encoding
        if suffix == '.md':
            title = re.search(r'^#{1,6}\s+(.+?)\s*#*\s*$', text, re.MULTILINE)
            if title:
                document.title = title.group(1)
        _add(document, text, '全文', max_chunk_chars)
    elif suffix in ('.docx', '.doc', '.word'):
        _read_word(source, document, max_chunk_chars)
    elif suffix in ('.pptx', '.potx'):
        _read_pptx(source, document, max_chunk_chars)
    elif suffix in IMAGE_EXTENSIONS:
        _read_image(source, document, max_chunk_chars, ocr, ocr_language,
                    str(tessdata) if tessdata else None, asset_dir, allow_image_only)
    else:
        _read_pdf(source, document, max_chunk_chars, Path(asset_dir).resolve() if asset_dir else None,
                  ocr, ocr_language, str(tessdata) if tessdata else None, allow_image_only, collapse_builds, ocr_fallback)
    if not document.sections:
        raise SourceExtractionError(f'{source.name}: 没有可提取的文本内容，请检查文件；图片资料请先 OCR。')
    document.metadata['chunk_count'] = len(document.sections)
    document.metadata['text_chars'] = sum(len(section.text) for section in document.sections)
    return document


def extract_sources(paths: Iterable[str | Path], *, source_reader=None, **kwargs) -> list[SourceDocument]:
    """Keep input order; duplicate input files are retained with unambiguous IDs."""
    documents, seen = [], set()
    for path in paths:
        document = (source_reader or extract_source)(path, **kwargs)
        if document.id in seen:
            base_id, count = document.id, 2
            while f'{base_id}_{count}' in seen:
                count += 1
            new_id = f'{base_id}_{count}'
            for section in document.sections:
                section.id = section.id.replace(base_id + ':', new_id + ':', 1)
                section.asset_ids = [a.replace(base_id + ':', new_id + ':', 1) for a in section.asset_ids]
            for asset in document.assets:
                asset['id'] = asset['id'].replace(base_id + ':', new_id + ':', 1)
            document.id = new_id
        seen.add(document.id)
        documents.append(document)
    if not documents:
        raise SourceExtractionError('请至少选择一份资料文件。')
    return documents
