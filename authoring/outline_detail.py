"""Teaching-depth contract and source-grounded numbered-step coverage."""
from collections import Counter
import json
import re

OUTLINE_DETAILS = {"detailed", "compact"}
_STEP = re.compile(r"^(?:#{1,6}\s*)?(?:第(?P<cn>[零一二两三四五六七八九十\d]+)步|"
                   r"Step\s*(?P<en>\d+))\s*[:：、.\-]?\s*.*$", re.I)
_DIGITS = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
           "六": 6, "七": 7, "八": 8, "九": 9}


def _document(source_id):
    return source_id.rsplit(":s", 1)[0]


def _number(value):
    if value.isdigit():
        return int(value)
    if value in _DIGITS:
        return _DIGITS[value]
    if value.count("十") == 1:
        tens, ones = value.split("十")
        if (not tens or tens in _DIGITS) and (not ones or ones in _DIGITS):
            return (_DIGITS[tens] if tens else 1) * 10 + (_DIGITS[ones] if ones else 0)
    return None


def source_steps(sources):
    """Read explicit step headings, ignoring code examples and ambiguous numbering."""
    units, seen, fences = [], set(), {}
    for source in sources:
        document = _document(source["id"])
        fenced = fences.get(document, False)
        for line in source["text"].splitlines():
            text = line.strip()
            if text.startswith(("```", "~~~")):
                fenced = not fenced
                continue
            if fenced or len(text) > 120:
                continue
            match = _STEP.match(text)
            if not match:
                continue
            number = _number(match.group("cn") or match.group("en"))
            if number is None:
                continue
            title = re.sub(r"^#{1,6}\s*", "", text).strip()
            key = (document, number, title)
            if key in seen:
                continue
            seen.add(key)
            marker = re.match(r"(?:第[^步]+步|Step\s*\d+)", title, re.I).group()
            units.append({"document": document, "source_ref": source["id"], "number": number,
                          "marker": marker, "title": title})
        fences[document] = fenced
    counts = Counter((unit["document"], unit["number"]) for unit in units)
    ambiguous = {document for (document, _), count in counts.items() if count > 1}
    return [unit for unit in units if unit["document"] not in ambiguous]


def validate_step_coverage(outline, sources, *, detail="detailed", slide_count=None):
    if detail not in OUTLINE_DETAILS:
        raise ValueError("outline_detail 必须为 detailed 或 compact")
    if detail == "compact" or slide_count is not None:
        return {"checked": False, "reason": "compact_or_fixed_count", "steps": []}
    units = source_steps(sources)
    if len(units) < 2:
        return {"checked": False, "reason": "no_unambiguous_numbered_process", "steps": []}
    coverage = [[] for _ in units]
    patterns = []
    for unit in units:
        marker = re.escape(unit['marker']) + (r'(?!\d)' if unit['marker'].lower().startswith('step') else '')
        patterns.append(re.compile(rf"(?:{marker}|第0*{unit['number']}步|Step\s*0*{unit['number']}(?!\d))", re.I))
    for page in outline["slides"]:
        if page["slide_type"] != "content":
            continue
        documents = {_document(ref) for ref in page["source_refs"]}
        def matches(text):
            return [index for index, (unit, pattern) in enumerate(zip(units, patterns))
                    if unit["document"] in documents and pattern.search(text)]
        focused = matches(page["title"]) or matches("\n".join(page["content_points"]))
        if len(focused) == 1:
            coverage[focused[0]].append(page["index"])
    missing = [unit["title"] for unit, pages in zip(units, coverage) if not pages]
    if missing:
        raise ValueError("自动详细教学大纲缺少以下步骤的独立内容页：" + "；".join(missing) +
                         "。请按来源步骤拆页，在标题或 content_points 中保留步骤编号；"
                         "概览页不能替代分步教学，允许增加页数并重排连续 index。")
    return {"checked": True, "steps": [{**unit, "pages": pages} for unit, pages in zip(units, coverage)]}


def validate_unit_coverage(outline, *, required=False):
    """Every detailed teaching task needs a dedicated content-page binding."""
    units = outline.get('learning_units')
    if not units:
        if required:
            raise ValueError('详细教学大纲缺少讲解单元台账，请先识别来源中的独立概念、步骤、案例、错误和定位任务')
        return {'checked': False, 'units': []}
    coverage = {unit['id']: [] for unit in units}
    errors = []
    for page in outline['slides']:
        if page['slide_type'] != 'content':
            continue
        refs = page.get('learning_unit_ids', [])
        if (not isinstance(refs, list) or len(refs) != 1 or
                not isinstance(refs[0], str) or refs[0] not in coverage):
            actual = json.dumps(page['learning_unit_ids'], ensure_ascii=False) if 'learning_unit_ids' in page else '缺失'
            errors.append(f"详细教学第 {page['index']} 页必须且只可绑定一个独立讲解单元；"
                          f"learning_unit_ids 当前值：{actual}")
            continue
        coverage[refs[0]].append(page['index'])
    missing = [f"{unit['id']}（{unit['title']}）" for unit in units if not coverage[unit['id']]]
    if missing:
        errors.append('详细教学缺少以下讲解单元的独立内容页：' + '；'.join(missing))
    if errors:
        errors.append('learning_unit_ids 必须使用单元素数组，允许的台账 id：' +
                      json.dumps(list(coverage), ensure_ascii=False) +
                      '。逐页选择与内容对应的一个 id；多单元内容须拆页。'
                      '本次自动详细教学允许补充独立内容页并重排连续 index，保留其他有效页面。'
                      '不能把定义、步骤、错误案例与定位任务打包，不能删除或合并台账；'
                      '目录、概览和总结不算独立教学覆盖。请一次修复上述全部页面及缺失覆盖。')
        raise ValueError('\n'.join(errors))
    return {'checked': True, 'units': [{**unit, 'pages': coverage[unit['id']]} for unit in units]}
