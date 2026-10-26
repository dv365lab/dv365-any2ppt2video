"""Read Office pages through an isolated, cached PDF export of a temporary copy."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
import zipfile

from .sources import SourceExtractionError, _add, extract_source
from .templates import open_template
from process_runtime import console_python

_VERSION = 1
_OFFICE_TIMEOUT = 180
_EXTENSIONS = {'.pptx', '.potx', '.docx', '.doc', '.word'}
_OLE = bytes.fromhex('D0CF11E0A1B11AE1')


def _file_hash(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def _source_identity(source):
    digest = hashlib.sha256(str(source).encode('utf-8'))
    with source.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def _check_external_links(source):
    if not zipfile.is_zipfile(source):
        return
    try:
        with zipfile.ZipFile(source) as package:
            for name in package.namelist():
                if not name.endswith('.rels'):
                    continue
                for relationship in ET.fromstring(package.read(name)):
                    if (relationship.get('TargetMode') == 'External'
                            and not relationship.get('Type', '').endswith('/hyperlink')):
                        raise SourceExtractionError('Office 资料包含会自动读取的外部链接/媒体；请先嵌入文件或另存为 PDF 后导入。')
    except (zipfile.BadZipFile, ET.ParseError) as error:
        raise SourceExtractionError('Office 文件关系数据损坏，无法安全导出完整页面。') from error


def _office_identity(pid):
    import win32api
    import win32con
    import win32process
    handle = win32api.OpenProcess(win32con.PROCESS_QUERY_INFORMATION | win32con.PROCESS_VM_READ,
                                  False, pid)
    try:
        return {'pid': pid, 'name': Path(win32process.GetModuleFileNameEx(handle, 0)).name.lower(),
                'created': str(win32process.GetProcessTimes(handle)['CreationTime'])}
    finally:
        handle.Close()


def _office_process_ids(name):
    import win32process
    result = set()
    for pid in win32process.EnumProcesses():
        try:
            if _office_identity(pid)['name'] == name:
                result.add(pid)
        except Exception:
            pass  # Protected/unrelated processes need not be inspected further.
    return result


def _convert_with_com(source, output, owner_file):
    import pythoncom
    import win32com.client
    powerpoint = source.suffix.lower() in {'.pptx', '.potx'}
    executable = 'powerpnt.exe' if powerpoint else 'winword.exe'
    existing = _office_process_ids(executable)
    if existing:
        raise SourceExtractionError('检测到已有 Office 实例；为保护用户打开的文档，本次不接管它。请关闭对应应用后重试，或先另存为 PDF。')
    application = opened = None
    owned = False
    settings = []
    def setting(target, name, value):
        previous = getattr(target, name)
        setattr(target, name, value)
        settings.append((target, name, previous))
    pythoncom.CoInitialize()
    try:
        application = win32com.client.DispatchEx('PowerPoint.Application' if powerpoint else 'Word.Application')
        # PowerPoint has no reliable Application.HWND in every Office type
        # library. With no pre-existing instance, exactly one new process is
        # required before opening anything or recording cleanup authority.
        created = _office_process_ids(executable) - existing
        if len(created) != 1:
            raise SourceExtractionError('无法确认独立 Office 转换进程，未打开资料；请先另存为 PDF。')
        pid = created.pop()
        identity = _office_identity(pid)
        documents = application.Presentations if powerpoint else application.Documents
        if pid in existing or identity['name'] != executable or int(documents.Count) != 0:
            raise SourceExtractionError('无法创建独立的 Office 转换实例；未打开或修改用户文档，请先另存为 PDF 后导入。')
        owned = True
        Path(owner_file).write_text(json.dumps({'owned': True, **identity}), encoding='utf-8')
        setting(application, 'AutomationSecurity', 3)  # msoAutomationSecurityForceDisable
        setting(application, 'DisplayAlerts', 1 if powerpoint else 0)
        if powerpoint:
            opened = documents.Open(str(source), True, False, False)  # read-only, no window
            pages = int(opened.Slides.Count)
            ranges = opened.PrintOptions.Ranges
            ranges.ClearAll()
            print_range = ranges.Add(1, pages)
            # ppFixedFormatTypePDF=2, print intent=2, ppPrintOutputSlides=1,
            # PrintHiddenSlides=msoTrue, ppPrintAll=1. All source slides survive.
            opened.ExportAsFixedFormat(str(output), 2, 2, 0, 1, 1, -1, print_range, 1)
        else:
            setting(application, 'Visible', False)
            setting(application.Options, 'UpdateLinksAtOpen', False)
            setting(application.Options, 'UpdateFieldsAtPrint', False)
            setting(application.Options, 'UpdateLinksAtPrint', False)
            opened = documents.Open(str(source), ConfirmConversions=False, ReadOnly=True,
                                    AddToRecentFiles=False, PasswordDocument='', WritePasswordDocument='')
            opened.Repaginate()
            pages = int(opened.ComputeStatistics(2))  # wdStatisticPages
            opened.ExportAsFixedFormat(str(output), 17, False, 0, 0)  # PDF, all document pages
        return {'pages': pages, 'kind': 'powerpoint' if powerpoint else 'word'}
    finally:
        if opened is not None:
            try:
                opened.Close() if powerpoint else opened.Close(SaveChanges=False)
            except Exception:
                pass
        for target, name, previous in reversed(settings):
            try:
                setattr(target, name, previous)
            except Exception:
                pass
        if owned and application is not None:
            try:
                documents = application.Presentations if powerpoint else application.Documents
                if int(documents.Count) == 0:
                    application.Quit() if powerpoint else application.Quit(SaveChanges=False)
            except Exception:
                pass
        pythoncom.CoUninitialize()


def _run_worker(source, output, status, owner, progress=None):
    if os.name != 'nt':
        raise SourceExtractionError('Office 原生结构图提取需要 Windows、Microsoft Office 和 pywin32；请先另存为 PDF。')
    emit = progress or (lambda message: None)
    request = Path(status).with_name('request.json')
    request.write_text(json.dumps({'source': str(source), 'output': str(output),
                                  'status': str(status), 'owner': str(owner)}), encoding='utf-8')
    command = [console_python(), '-m', 'authoring.office_sources', '--worker', str(request)]
    process = subprocess.Popen(command, cwd=Path(__file__).resolve().parents[1],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding='utf-8', errors='replace', creationflags=subprocess.CREATE_NO_WINDOW)
    deadline = time.monotonic() + _OFFICE_TIMEOUT
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(command, _OFFICE_TIMEOUT)
            try:
                output_text, _ = process.communicate(timeout=min(20, remaining))
                break
            except subprocess.TimeoutExpired:
                emit('Office 页面导出仍在进行；完成后检查全部页数。')
        if process.returncode:
            raise SourceExtractionError('Office 页面导出失败：' + output_text.strip()[-1500:])
    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate()
        # Office may have accepted another user document after creation. Its
        # original PID/creation receipt is not permission to terminate it now.
        raise SourceExtractionError(f'Office 页面导出超时（超过 {_OFFICE_TIMEOUT} 秒），已停止转换工作进程；'
                                    '未强制关闭 Office，请检查应用状态后重试或先另存为 PDF。') from None
    except BaseException:
        if process.poll() is None:
            process.kill()
            process.communicate()
        raise


def _pdf_pages(path, expected):
    import pymupdf as fitz
    try:
        with fitz.open(path) as pdf:
            count = len(pdf)
            if pdf.needs_pass or count < 1 or count != expected:
                raise ValueError(f'预期 {expected} 页，实际 {count} 页')
            return count
    except Exception as error:
        raise SourceExtractionError(f'Office 导出 PDF 的完整页数校验失败（含隐藏页及尾页）：{error}') from error


def extract_office_source(path, cache_dir, *, max_chunk_chars=6000, ocr=True, tessdata=None, progress=None):
    if max_chunk_chars < 1:
        raise ValueError('max_chunk_chars 必须大于 0')
    source = Path(path).expanduser().resolve()
    if not source.is_file() or source.suffix.lower() not in _EXTENSIONS:
        raise SourceExtractionError('Office 结构图来源必须为存在的 PPTX/POTX/DOCX/DOC/WORD 文件。')
    _check_external_links(source)
    emit = progress or (lambda message: None)
    identity = _source_identity(source)
    source_hash = _file_hash(source)
    # A rendered page is not the old paragraph/shape chunk with the same ordinal.
    # Keep their citation namespaces distinct so old imported outlines fail
    # visibly instead of silently referring to a different part of the source.
    source_id = 'src_' + identity[:16] + '_pages'
    directory = Path(cache_dir).expanduser().resolve() / f'{identity}-v{_VERSION}'
    pdf_path, receipt_path = directory / 'source.pdf', directory / 'conversion.json'
    notes, slide_count = [], None
    if source.suffix.lower() in {'.pptx', '.potx'}:
        presentation = open_template(source)
        slide_count = len(presentation.slides)
        notes = [(index, slide.notes_slide.notes_text_frame.text)
                 for index, slide in enumerate(presentation.slides, 1) if slide.has_notes_slide]
    receipt = None
    try:
        saved = json.loads(receipt_path.read_text(encoding='utf-8'))
        if (saved['version'] != _VERSION or saved['source_identity'] != identity
                or saved['pdf_sha256'] != _file_hash(pdf_path)
                or type(saved.get('pages')) is not int or saved['pages'] < 1):
            raise ValueError('stale PDF export')
        _pdf_pages(pdf_path, slide_count if slide_count is not None else saved['pages'])
        receipt = saved
        emit(f'复用 Office 完整页面导出：{source.name}')
    except (OSError, ValueError, KeyError, TypeError):
        pass
    if receipt is None:
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='office-export-', dir=directory, ignore_cleanup_errors=True) as temporary:
            scratch = Path(temporary)
            suffix = source.suffix.lower()
            if suffix in {'.docx', '.doc', '.word'}:
                suffix = '.docx' if zipfile.is_zipfile(source) else '.doc'
                if suffix == '.doc' and source.read_bytes()[:8] != _OLE:
                    raise SourceExtractionError('旧版 Word 文件不是有效的 OLE/OOXML 文档。')
            copied = scratch / ('source' + suffix)
            shutil.copy2(source, copied)
            if _file_hash(copied) != source_hash:
                raise SourceExtractionError('源文件在准备导出时发生变化，请重试。')
            exported, status, owner = scratch / 'export.pdf', scratch / 'status.json', scratch / 'owner.json'
            emit(f'导出 Office 完整页面与原生结构图：{source.name}')
            _run_worker(copied, exported, status, owner, emit)
            try:
                converted = json.loads(status.read_text(encoding='utf-8'))
                expected = slide_count if slide_count is not None else converted['pages']
                if type(expected) is not int or expected < 1:
                    raise ValueError('invalid page count')
                _pdf_pages(exported, expected)
            except (OSError, ValueError, KeyError, TypeError) as error:
                raise SourceExtractionError(f'Office 页面导出结果无法完整核验：{error}') from error
            if _source_identity(source) != identity:
                raise SourceExtractionError('源文件在导出期间发生变化，请重试；未改写原文件。')
            receipt = {'version': _VERSION, 'source_identity': identity,
                       'pdf_sha256': _file_hash(exported), 'pages': expected}
            os.replace(exported, pdf_path)
            saved_receipt = scratch / 'receipt.json'
            saved_receipt.write_text(json.dumps(receipt), encoding='utf-8')
            os.replace(saved_receipt, receipt_path)
    extract_options = dict(source_id=source_id, max_chunk_chars=max_chunk_chars,
        asset_dir=directory / 'pages', tessdata=tessdata, allow_image_only=True, collapse_builds=False)
    ocr_failure = None
    try:
        document = extract_source(pdf_path, ocr=ocr, **extract_options)
    except SourceExtractionError as error:
        if not ocr or 'OCR' not in str(error):
            raise
        ocr_failure = str(error)
        document = extract_source(pdf_path, ocr=False, **extract_options)
        document.warnings.append('Office 页面 OCR 未完成，已保留完整页面图像交由视觉读图；未跳过无文本图形页。')
    document.path, document.title = str(source), source.stem
    document.metadata.update(extension=source.suffix.lower(), size_bytes=source.stat().st_size,
        rendered_pdf_path=str(pdf_path), office_conversion_version=_VERSION,
        office_source_sha256=source_hash, office_rendered_page_count=receipt['pages'])
    if ocr_failure:
        document.metadata['office_ocr_fallback'] = ocr_failure
    for number, text in notes:
        _add(document, text, f'第 {number} 页 · 原始Notes', max_chunk_chars)
    document.metadata.update(chunk_count=len(document.sections), text_chars=sum(len(s.text) for s in document.sections))
    return document


if __name__ == '__main__':
    try:
        if len(sys.argv) != 3 or sys.argv[1] != '--worker':
            raise ValueError('This module is an internal Office export worker.')
        request = json.loads(Path(sys.argv[2]).read_text(encoding='utf-8'))
        result = _convert_with_com(Path(request['source']), Path(request['output']), Path(request['owner']))
        Path(request['status']).write_text(json.dumps(result), encoding='utf-8')
    except Exception as error:
        print(f'{type(error).__name__}: {error}', file=sys.stderr, flush=True)
        raise SystemExit(1)
