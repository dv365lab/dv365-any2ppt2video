"""Persistent, data-only pronunciation rules shared by every narration backend."""
from __future__ import annotations

import html
import json
from pathlib import Path
import re

DEFAULT_RULES_PATH = Path(__file__).resolve().parent / 'config' / 'pronunciation.json'
DEFAULT_PRON_MAP = {
    'UVM': 'U V M', 'OVM': 'O V M', 'VMM': 'V M M',
    'AXI': 'A X I', 'AHB': 'A H B', 'APB': 'A P B', 'ACE': 'A C E', 'CHI': 'C H I',
    'PCIe': 'P C I E', 'PCIE': 'P C I E', 'SoC': 'S O C', 'NoC': 'N O C',
    'DDR': 'D D R', 'LPDDR': 'L P D D R', 'DUT': 'D U T', 'VIP': 'V I P',
    'RTL': 'R T L', 'CDC': 'C D C', 'RDC': 'R D C', 'UPF': 'U P F', 'SDC': 'S D C',
    'SVA': 'S V A', 'TLM': 'T L M', 'DPI': 'D P I', 'VCS': 'V C S',
    'GLS': 'G L S', 'ECO': 'E C O', 'IP': 'I P', 'ISA': 'I S A',
}
DEFAULT_RULES = {'schema_version': 1, 'read_hex': True, 'hex_prefix': '十六进制',
                 'spell_uppercase_acronyms': True, 'case_sensitive_terms': False, 'regex_rules': []}
DIGITS = dict(zip('0123456789', '零一二三四五六七八九'))
HEX_LITERAL_RE = re.compile(r'(?<![A-Za-z0-9_])0[xX][0-9A-Fa-f]+(?:_[0-9A-Fa-f]+)*(?![A-Za-z0-9_])')
ACRONYM_RE = re.compile(r'(?<![A-Za-z0-9_])[A-Z][A-Z0-9]+(?![A-Za-z0-9_])')


def _read_json(path):
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except (ValueError, OSError) as error:
        raise ValueError(f'无法读取配音规则文件 {path}：{error}') from None
    if not isinstance(data, dict):
        raise ValueError(f'配音规则文件必须是 JSON 对象：{path}')
    return data


def _validate_settings(data):
    if not isinstance(data, dict):
        raise ValueError('配音规则设置必须是 JSON 对象')
    unknown = set(data) - set(DEFAULT_RULES) - {'terms'}
    if unknown:
        raise ValueError('未知配音规则字段：' + ', '.join(sorted(unknown)))
    if type(data.get('schema_version', 1)) is not int or data.get('schema_version', 1) != 1:
        raise ValueError('配音规则 schema_version 必须为 1')
    for name in ('read_hex', 'spell_uppercase_acronyms', 'case_sensitive_terms'):
        if name in data and type(data[name]) is not bool:
            raise ValueError(f'{name} 必须是 true 或 false')
    if 'hex_prefix' in data and (not isinstance(data['hex_prefix'], str) or not 1 <= len(data['hex_prefix'].strip()) <= 40):
        raise ValueError('hex_prefix 必须是 1–40 字符的文本')
    if 'regex_rules' in data and not isinstance(data['regex_rules'], list):
        raise ValueError('regex_rules 必须是数组')
    if 'terms' in data and not isinstance(data['terms'], dict):
        raise ValueError('terms 必须是术语和读法的 JSON 对象')


def _validate_terms(terms):
    if not isinstance(terms, dict):
        raise ValueError('术语表必须是 JSON 对象')
    for term, value in terms.items():
        if not isinstance(term, str) or not term:
            raise ValueError('术语键必须是非空字符串')
        if isinstance(value, dict):
            if not isinstance(value.get('phoneme'), str) or not value['phoneme']:
                raise ValueError(f'术语 {term} 的 phoneme 必须是非空字符串')
            if value.get('alphabet', 'sapi') not in ('sapi', 'ipa', 'ups', 'x-sampa'):
                raise ValueError(f'术语 {term} 的 alphabet 不受支持')
            if not isinstance(value.get('text', term), str):
                raise ValueError(f'术语 {term} 的 text 必须是字符串')
        elif not isinstance(value, str):
            raise ValueError(f'术语 {term} 的读法必须为字符串或 phoneme 对象')


def load_pronunciation_rules(pron_map_path=None, *, no_default=False, rules_path=None):
    """Read afresh at each speech segment; later term layers override earlier ones."""
    settings = dict(DEFAULT_RULES)
    layers = [] if no_default else [DEFAULT_PRON_MAP]
    if no_default:
        settings.update(read_hex=False, spell_uppercase_acronyms=False)
    else:
        path = Path(rules_path) if rules_path is not None else DEFAULT_RULES_PATH
        if path.exists() or rules_path is not None:
            data = _read_json(path)
            _validate_settings(data)
            settings.update({k: v for k, v in data.items() if k != 'terms'})
            layers.append(data.get('terms', {}))
    if pron_map_path:
        data = _read_json(pron_map_path)
        if data.get('schema_version') == 1:
            _validate_settings(data)
            settings.update({k: v for k, v in data.items() if k != 'terms'})
            layers.append(data.get('terms', {}))
        else:
            layers.append(data)
    merged = {}
    for layer in layers:
        _validate_terms(layer)
        for term, value in layer.items():
            merged[term if settings['case_sensitive_terms'] else term.casefold()] = (term, value)
    terms = dict(merged.values())
    return {'pron_map': terms, 'rules': settings}


def build_pron_patterns(pron_map, *, rules=None):
    settings = {**DEFAULT_RULES, **(rules or {})}
    _validate_settings(settings)
    _validate_terms(pron_map)
    patterns = []
    if settings['read_hex']:
        prefix = settings['hex_prefix'].strip()
        patterns.append((HEX_LITERAL_RE, lambda match, prefix=prefix:
            prefix + ' ' + ' '.join(DIGITS.get(char, char.upper()) for char in match.group()[2:] if char != '_')))
    for index, rule in enumerate(settings['regex_rules'], 1):
        if not isinstance(rule, dict) or set(rule) - {'name', 'pattern', 'replacement', 'case_sensitive', 'mode', 'group', 'prefix'}:
            raise ValueError(f'regex_rules 第 {index} 项包含未知字段')
        if 'name' in rule and not isinstance(rule['name'], str):
            raise ValueError(f'regex_rules 第 {index} 项的 name 必须是文本')
        if not isinstance(rule.get('pattern'), str) or not rule['pattern']:
            raise ValueError(f'regex_rules 第 {index} 项需要非空 pattern')
        mode = rule.get('mode', 'replace')
        if mode not in ('replace', 'spell_characters'):
            raise ValueError(f'regex_rules 第 {index} 项的 mode 只能是 replace 或 spell_characters')
        if type(rule.get('case_sensitive', True)) is not bool:
            raise ValueError(f'regex_rules 第 {index} 项的 case_sensitive 必须为布尔值')
        try:
            compiled = re.compile(rule['pattern'], 0 if rule.get('case_sensitive', True) else re.I)
            if mode == 'replace':
                if not isinstance(rule.get('replacement'), str):
                    raise ValueError(f'regex_rules 第 {index} 项需要文本 replacement')
                # Compile the replacement, including group references, without executing code.
                compiled.sub(rule['replacement'], '')
        except (re.error, IndexError) as error:
            raise ValueError(f'regex_rules 第 {index} 项无效：{error}') from None
        empty = compiled.search('')
        if empty is not None and empty.start() == empty.end():
            raise ValueError(f'regex_rules 第 {index} 项不允许空匹配')
        if mode == 'replace':
            replacement = rule['replacement']
            patterns.append((compiled, lambda match, replacement=replacement: match.expand(replacement)))
        else:
            group = rule.get('group', 0)
            if not ((type(group) is int and 0 <= group <= compiled.groups)
                    or (isinstance(group, str) and group in compiled.groupindex)):
                raise ValueError(f'regex_rules 第 {index} 项的 group 不存在')
            prefix = rule.get('prefix', '')
            if not isinstance(prefix, str) or len(prefix) > 80:
                raise ValueError(f'regex_rules 第 {index} 项的 prefix 必须为不超过 80 字符的文本')
            if 'replacement' in rule:
                raise ValueError(f'regex_rules 第 {index} 项逐字模式请使用 prefix，不使用 replacement')
            def spell(match, group=group, prefix=prefix):
                value = match.group(group)
                if not value:
                    raise ValueError('逐字配音规则的分组不能为空')
                value = ' '.join(DIGITS.get(c, c.upper()) for c in value if c not in '_ \t')
                return (prefix.strip() + ' ' + value).strip()
            patterns.append((compiled, spell))
    normalized = {}
    case_sensitive = settings['case_sensitive_terms']
    for term, replacement in pron_map.items():
        normalized[term if case_sensitive else term.casefold()] = (term, replacement)
    for term, replacement in sorted(normalized.values(), key=lambda item: -len(item[0])):
        expression = re.escape(term)
        if re.fullmatch(r'[A-Za-z0-9]+', term):
            expression = rf'(?<![A-Za-z0-9]){expression}(?![A-Za-z0-9])'
        patterns.append((re.compile(expression, 0 if case_sensitive else re.I), replacement))
    # A word-reading exception such as AMBA -> Amba also owns its numbered
    # versions. Keep exact version entries/custom regex ahead of this fallback,
    # and keep explicit initialisms (AXI -> A X I) on their existing path.
    for term, replacement in sorted(normalized.values(), key=lambda item: -len(item[0])):
        if (isinstance(replacement, str) and re.fullmatch(r'[A-Za-z]+', term)
                and replacement.casefold() == term.casefold()):
            expression = rf'(?<![A-Za-z0-9_]){re.escape(term)}(?=[0-9])(?![0-9.]*[A-Za-z_])'
            patterns.append((re.compile(expression, 0 if case_sensitive else re.I), replacement + ' '))
    if settings['spell_uppercase_acronyms']:
        patterns.append((ACRONYM_RE, lambda match: ' '.join(DIGITS.get(c, c) for c in match.group())
                         if sum(c.isalpha() for c in match.group()) >= 2 else match.group()))
    return patterns


def _replace_pron(text, patterns, ssml):
    # Each pattern owns its groups/flags; replacements are never scanned again.
    matches = []
    hex_spans = [match.span() for pattern, _ in patterns if pattern is HEX_LITERAL_RE for match in pattern.finditer(text)]
    for priority, (pattern, replacement) in enumerate(patterns):
        for match in pattern.finditer(text):
            if match.start() == match.end():
                raise ValueError('配音正则规则不允许空匹配')
            if pattern is not HEX_LITERAL_RE and any(match.start() < end and match.end() > start for start, end in hex_spans):
                continue
            matches.append((match.start(), priority, match.end(), match, replacement))
    parts, cursor = [], 0
    for start, _, end, match, replacement in sorted(matches, key=lambda row: (row[0], row[1])):
        if start < cursor:
            continue
        before = text[cursor:start]
        parts.append(html.escape(before) if ssml else before)
        if callable(replacement):
            replacement = replacement(match)
        fallback = replacement.get('text', match.group()) if isinstance(replacement, dict) else replacement
        if ssml and isinstance(replacement, dict):
            parts.append(f'<phoneme alphabet="{replacement.get("alphabet", "sapi")}" '
                         f'ph="{html.escape(replacement["phoneme"], quote=True)}">{html.escape(fallback)}</phoneme>')
        else:
            parts.append(html.escape(fallback) if ssml else fallback)
        cursor = end
    parts.append(html.escape(text[cursor:]) if ssml else text[cursor:])
    return ''.join(parts)


def apply_pron(text, patterns):
    return _replace_pron(text, patterns, False)


def pron_ssml(text, patterns):
    return _replace_pron(text, patterns, True)
