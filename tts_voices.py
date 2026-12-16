"""Friendly, backend-specific voice choices with optional live Edge refresh.

Presets checked against Edge's live catalogue and vendor documentation:
https://learn.microsoft.com/azure/ai-services/speech-service/language-support
https://developers.openai.com/api/docs/guides/text-to-speech
"""
from __future__ import annotations

import asyncio
from pathlib import Path
import re


LOCAL_VOICE = Path(__file__).resolve().with_name('My-AI-Voice.MP3')
LOCAL_LABEL = f'{LOCAL_VOICE.name} · 本地音色克隆'
TTS_BACKENDS = ('edge', 'local', 'openai', 'cmd', 'azure')


_MICROSOFT = [
    ('zh-CN-YunxiNeural', '云希 · 男声 · 普通话'),
    ('zh-CN-XiaoxiaoNeural', '晓晓 · 女声 · 普通话'),
    ('zh-CN-YunjianNeural', '云健 · 男声 · 普通话'),
    ('zh-CN-XiaoyiNeural', '晓伊 · 女声 · 普通话'),
    ('zh-CN-YunyangNeural', '云扬 · 男声 · 普通话'),
    ('zh-CN-YunxiaNeural', '云夏 · 男声 · 普通话'),
    ('zh-CN-liaoning-XiaobeiNeural', '晓北 · 女声 · 东北话'),
    ('zh-CN-shaanxi-XiaoniNeural', '晓妮 · 女声 · 陕西话'),
    ('zh-HK-HiuGaaiNeural', '晓佳 · 女声 · 粤语'),
    ('zh-HK-WanLungNeural', '云龙 · 男声 · 粤语'),
    ('zh-TW-HsiaoChenNeural', '晓臻 · 女声 · 台湾普通话'),
    ('zh-TW-YunJheNeural', '云哲 · 男声 · 台湾普通话'),
    ('en-US-JennyNeural', 'Jenny · 女声 · 美式英语'),
    ('en-US-GuyNeural', 'Guy · 男声 · 美式英语'),
    ('en-US-AriaNeural', 'Aria · 女声 · 美式英语'),
    ('en-GB-SoniaNeural', 'Sonia · 女声 · 英式英语'),
    ('en-GB-RyanNeural', 'Ryan · 男声 · 英式英语'),
]
_NAMES = dict(_MICROSOFT)
_LOCALES = {'zh-CN': '普通话', 'zh-CN-liaoning': '东北话', 'zh-CN-shaanxi': '陕西话',
            'zh-HK': '粤语', 'zh-TW': '台湾普通话', 'en-US': '美式英语', 'en-GB': '英式英语'}
_OPENAI = ('alloy', 'ash', 'coral', 'echo', 'fable', 'onyx', 'nova', 'sage', 'shimmer')


def _option(identifier: str, label: str) -> dict[str, str]:
    return {'id': identifier, 'label': f'{label} [{identifier}]'}


def default_voice(backend: str) -> str:
    return {'edge': 'zh-CN-YunxiNeural', 'azure': 'zh-CN-XiaoxiaoNeural',
            'openai': 'alloy', 'cmd': '', 'local': LOCAL_VOICE.name}.get(backend, '')


def voice_options(backend: str, edge_catalog=None) -> list[dict[str, str]]:
    local = {'id': LOCAL_VOICE.name, 'label': LOCAL_LABEL}
    if backend == 'local':
        return [local]
    if backend == 'edge':
        online = [dict(item) for item in edge_catalog] if edge_catalog is not None else [_option(*item) for item in _MICROSOFT]
        return [local, *online] if LOCAL_VOICE.is_file() else online
    if backend == 'azure':
        # Separate defaults/catalogue: Azure availability also depends on region.
        return [_option(identifier, name) for identifier, name in _MICROSOFT if identifier != 'zh-CN-YunxiaNeural']
    if backend == 'openai':
        return [_option(identifier, identifier.capitalize() + ' · OpenAI') for identifier in _OPENAI]
    return []


def voice_labels(backend: str, edge_catalog=None) -> list[str]:
    return [item['label'] for item in voice_options(backend, edge_catalog)]


def voice_id(backend: str, selection: str, edge_catalog=None) -> str:
    selection = str(selection or '').strip()
    if backend in ('edge', 'local') and selection in (LOCAL_LABEL, str(LOCAL_VOICE)):
        return LOCAL_VOICE.name
    for item in voice_options(backend, edge_catalog):
        if selection in (item['label'], item['id']):
            return item['id']
    # An online choice remains resolvable when passed through the CLI builder.
    bracketed = re.search(r'\[([A-Za-z0-9_.:-]+)\]$', selection)
    return bracketed.group(1) if bracketed else selection


def voice_label(backend: str, identifier: str, edge_catalog=None) -> str:
    return next((item['label'] for item in voice_options(backend, edge_catalog)
                 if item['id'] == identifier), identifier)


def fetch_edge_voices(timeout: float = 25) -> list[dict[str, str]]:
    """Call from a worker thread; return the actual service catalogue or raise."""
    import edge_tts

    async def fetch():
        return await asyncio.wait_for(edge_tts.list_voices(), timeout=timeout)

    raw = asyncio.run(fetch())
    options, seen = [], set()
    for record in raw:
        identifier = record.get('ShortName', '')
        if not isinstance(identifier, str) or not identifier or identifier in seen:
            continue
        seen.add(identifier)
        name = _NAMES.get(identifier)
        if name is None:
            locale = record.get('Locale', '')
            friendly_locale = _LOCALES.get(locale, locale or '其他语言')
            gender = {'Male': '男声', 'Female': '女声'}.get(record.get('Gender'), '音色')
            short = identifier.removeprefix(locale + '-').removesuffix('Neural') if locale else identifier
            name = f'{short} · {gender} · {friendly_locale}'
        options.append(_option(identifier, name))
    if not options:
        raise RuntimeError('在线音色列表为空，已保留预置音色')
    # Common presets first; all other fetched voices remain selectable.
    order = {identifier: index for index, (identifier, _) in enumerate(_MICROSOFT)}
    options.sort(key=lambda item: (order.get(item['id'], len(order)), item['id']))
    return options
