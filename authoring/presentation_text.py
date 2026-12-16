"""Keep source bookkeeping out of audience-facing presentation copy."""
import re
import unicodedata

PUBLIC_COPY_RULE = ('页面标题、正文、图注和口播备注直接讲解技术内容，不出现“资料”“原资料”“原文”“原图”'
                    '或“第xx页”“资料第xx页”等来源化表述和页码引用。比较不同示例时直接说明差异，'
                    '保留事实、术语、技术数值、条件和不确定性，不介绍制作过程。')
_NUMBER = r'(?:[0-9０-９xXｘＸ]+|[零〇一二三四五六七八九十百千两]+)'
_MEMORY_PAGE = re.compile(r'((?:物理|虚拟)?内存|存储器|地址空间)第\s*(' + _NUMBER + r')\s*页')
_PAGE_REFERENCE = re.compile(
    r'(?:(?:原始资料|原资料|当前资料|资料)(?:中|的)?\s*)?第\s*'
    r'(?P<number>' + _NUMBER + r'(?:\s*[-–—~～至、]\s*(?:第\s*)?' + _NUMBER + r')*)\s*页')
_TEXT_FIELDS = ('title', 'subtitle', 'notes', 'caption', 'label', 'detail')


def _public_text_values(data):
    if not isinstance(data, dict):
        return
    for key in _TEXT_FIELDS:
        if isinstance(data.get(key), str):
            yield data[key]
    for key in ('bullets', 'items'):
        if isinstance(data.get(key), list):
            yield from (value for value in data[key] if isinstance(value, str))
    for key in ('columns', 'nodes', 'edges'):
        for item in data.get(key, []) if isinstance(data.get(key), list) else []:
            yield from _public_text_values(item)
    yield from _public_text_values(data.get('visual'))


def _page_key(match):
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', match['number']))


def _page_labels(values):
    keys = list(dict.fromkeys(_page_key(match) for value in values
                             for match in _PAGE_REFERENCE.finditer(_MEMORY_PAGE.sub(r'\1页\2', value))))
    if len(keys) == 1:
        return {keys[0]: '本页'}
    labels = ('一种呈现', '另一种呈现') if len(keys) == 2 else tuple(f'示例{index + 1}' for index in range(len(keys)))
    return dict(zip(keys, labels))


def normalize_public_text(value, page_labels=None):
    if not isinstance(value, str):
        return value
    # Memory page indices are technical values. Rephrase their typography
    # rather than treating them as removable document-page citations.
    value = _MEMORY_PAGE.sub(r'\1页\2', value)
    page_labels = _page_labels([value]) if page_labels is None else page_labels
    value = _PAGE_REFERENCE.sub(lambda match: page_labels.get(_page_key(match), '本页'), value)
    value = re.sub(r'(本页|一种呈现|另一种呈现|示例\d+)的转写中', r'\1中', value)
    value = re.sub(r'(本页|一种呈现|另一种呈现|示例\d+)转写', r'\1', value)
    for old, new in (('原资料结构图', '结构图'), ('原资料图', '示意图'),
                     ('原始资料', '资料'), ('原始文档', '文档'), ('原始图像', '图像'),
                     ('原始图片', '图片'), ('原文可辨标注', '可辨标注'),
                     ('原文标注', '标注'), ('原文依据', '依据'),
                     ('原资料', '资料'), ('原图中', '图中'), ('原图', '图示'), ('原文', '说明')):
        value = value.replace(old, new)
    for old, new in (('资料目录列出的主题', '主题概览'), ('资料目录', '主题目录'),
                     ('图和资料没有', '图中未'), ('当前资料', '当前信息'),
                     ('资料未提供', '尚未提供'), ('资料没有提供', '尚未提供'),
                     ('资料未给出', '尚未给出'), ('资料没有给出', '未给出'),
                     ('资料没有说明', '未明确说明'), ('资料未说明', '未明确说明'),
                     ('资料没有解释', '未作解释'), ('资料没有定义', '未定义'),
                     ('资料没有进一步说明', '未进一步说明'), ('资料没有进一步解释', '未进一步解释'),
                     ('资料未定义', '尚未定义'), ('资料未解释', '尚未解释'),
                     ('资料没有说', '未说明'), ('资料也没有', '也未'), ('资料没有', '当前未'),
                     ('资料按顺序把它们称为', '图中按顺序将它们称为'),
                     ('资料同时指出', '同时可以明确'), ('资料指出，', ''), ('资料指出', '可以明确'),
                     ('资料说明', '这里说明'), ('资料还称', '另有说明'), ('资料称', '这里说明'),
                     ('资料给出的', '当前示例中的'), ('资料能够确认的范围', '可确认的范围'),
                     ('资料本身的说明范围', '当前说明范围'), ('资料中的', '当前示例中的'),
                     ('资料提到', ''), ('资料不足', '当前信息不足'),
                     ('资料', '信息')):
        value = value.replace(old, new)
    return value


def normalize_public_item(data, page_labels=None):
    """Copy only display strings; leave citations, ids, image paths and evidence unchanged."""
    if not isinstance(data, dict):
        return data
    page_labels = _page_labels(_public_text_values(data)) if page_labels is None else page_labels
    result = dict(data)
    for key in _TEXT_FIELDS:
        if key in result:
            result[key] = normalize_public_text(result[key], page_labels)
    for key in ('bullets', 'items'):
        if isinstance(result.get(key), list):
            result[key] = [normalize_public_text(item, page_labels) for item in result[key]]
    for key in ('columns', 'nodes', 'edges'):
        if isinstance(result.get(key), list):
            result[key] = [normalize_public_item(item, page_labels) for item in result[key]]
    if isinstance(result.get('visual'), dict):
        result['visual'] = normalize_public_item(result['visual'], page_labels)
    return result
