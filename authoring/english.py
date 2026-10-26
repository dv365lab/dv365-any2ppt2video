"""Opt-in English delivery checks; ordinary authoring retains its contract."""
import re
import unicodedata

from .llm import StructuredOutputError

ENGLISH_MODE_VERSION = 1
_MATH_LETTERS = set('αβγδεθλμπρστφχωΔΘΛΠΣΦΨΩ')
_CJK_PUNCTUATION = set('、。；：！？（）【】《》「」『』')


def english_text_errors(value, path='text'):
    if not isinstance(value, str):
        return []  # Types and empty values are checked by the owning schema.
    foreign = ''.join(dict.fromkeys(char for char in value if
        char in _CJK_PUNCTUATION or (char.isalpha() and char not in _MATH_LETTERS
        and 'LATIN' not in unicodedata.name(char, ''))))
    return ([f'{path} contains non-English text ({foreign[:24]}). Translate the entire field into English, '
             'preserving facts, quantities, conditions and technical meaning.'] if foreign else [])


def english_word_count(value):
    return len(re.findall(r"[A-Za-z0-9]+(?:['’\-][A-Za-z0-9]+)*", value))


def english_content_fields(data):
    """Only audience-visible strings, grouped by their editable JSON paths."""
    fields = {key: data.get(key, '') for key in ('title', 'subtitle')}
    fields['bullets'] = '\n'.join(data.get('bullets', []))
    fields['columns'] = '\n'.join(text for column in data.get('columns', [])
        for text in [column.get('title', ''), *column.get('bullets', [])])
    visual = data.get('visual') or {}
    for key in ('title', 'caption'):
        fields['visual.' + key] = visual.get(key, '')
    for key, names in (('nodes', ('label', 'detail')), ('edges', ('label',)), ('columns', ('title',))):
        fields['visual.' + key] = '\n'.join(text for item in visual.get(key, [])
            for text in [*(item.get(name, '') for name in names), *item.get('items', [])])
    return {key: value for key, value in fields.items() if value.strip()}


def validate_english_content(data):
    errors, paths = [], set()
    def check(value, path, repair_path=None):
        issues = english_text_errors(value, path)
        if issues:
            errors.extend(issues)
            paths.add(repair_path or path)
    for field in ('title', 'subtitle'):
        check(data.get(field), field)
    for index, bullet in enumerate(data.get('bullets', [])):
        check(bullet, f'bullets[{index}]', 'bullets')
    for index, column in enumerate(data.get('columns', [])):
        check(column.get('title'), f'columns[{index}].title', 'columns')
        for bullet in column.get('bullets', []):
            check(bullet, f'columns[{index}].bullets', 'columns')
    visual = data.get('visual') or {}
    if visual.get('kind') == 'image':
        errors.append('English-only mode requires editable English diagrams or text. '
                      'Do not embed source images; express their supported information in English.')
        paths.add('visual')
    for field in ('title', 'caption'):
        check(visual.get(field), 'visual.' + field)
    for collection, fields in (('nodes', ('label', 'detail')), ('edges', ('label',)),
                               ('columns', ('title', 'items'))):
        for index, item in enumerate(visual.get(collection, [])):
            for field in fields:
                values = item.get(field, []) if field == 'items' else [item.get(field)]
                for value in values:
                    check(value, f'visual.{collection}[{index}].{field}', 'visual.' + collection)
    if errors:
        paths = {path for path in paths if not any(path.startswith(parent + '.') for parent in paths)}
        raise StructuredOutputError('\n'.join(errors), paths, repair_base=data)
    return data


def english_notes_minimum(slide, notes_words=None):
    if slide.get('slide_type') != 'content':
        return 1
    return 300 if notes_words is None else max(1, min(300, notes_words // 2))


def validate_english_notes(value, slide, notes_words=None):
    errors = english_text_errors(value, 'notes')
    minimum = english_notes_minimum(slide, notes_words)
    count = english_word_count(value) if isinstance(value, str) else 0
    if count < minimum:
        target = notes_words or (700 if slide.get('slide_type') == 'content' else 60)
        errors.append(f'notes has {count} English words; at least {minimum} words are required. '
            f'Expand the complete narration toward {target} English words using the supplied evidence. '
            'Explain the current page step by step, its mechanism, conditions and common misunderstandings; '
            'use clearly identified everyday analogies where helpful. Keep it natural to speak aloud. '
            'Preserve the page scope; do not repeat filler, invent facts or teach neighboring pages in advance.')
    if errors:
        raise StructuredOutputError('\n'.join(errors), ('notes',))
    return value
