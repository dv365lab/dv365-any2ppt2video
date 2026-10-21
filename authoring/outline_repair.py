"""Repair teaching coverage by restoring verified pages or generating only affected pages."""
from __future__ import annotations

import copy
import json
from dataclasses import replace
from pathlib import Path
import uuid

from .llm import (LLMClient, LLMError, LLMStructuredOutputError,
                  LLMConnectionError, LLMRateLimitError)
from .outline_detail import validate_unit_coverage
from .outline_prompts import (local_outline_prompt, local_outline_repair_prompt,
                             local_outline_recovery_prompt, LOCAL_OUTLINE_PROMPT_VERSION)
from .prompts import generation_system_prompt


def _bound(page, ids):
    refs = page.get('learning_unit_ids')
    return (isinstance(refs, list) and len(refs) == 1 and
            isinstance(refs[0], str) and refs[0] in ids)


def _renumber(outline):
    for index, page in enumerate(outline['slides'], 1):
        page['index'] = index
    return outline


def _compact_text_pages(outline, units):
    """Recover page slots without rewriting facts or combining distinct units.

    Only text plans of the same unit can be repacked. Their original headings,
    points, sources and visual instructions remain present verbatim. Illustrated
    pages and navigation retain their existing fields.
    """
    result = copy.deepcopy(outline)
    groups = {}
    for position, page in enumerate(result['slides']):
        if (page.get('slide_type') == 'content' and page.get('layout') == 'content'
                and page.get('visual_kind', 'none') == 'none' and _bound(page, units)):
            groups.setdefault(page['learning_unit_ids'][0], []).append(position)
    replacements, removed = {}, set()
    for unit_id, positions in groups.items():
        if len(positions) < 2:
            continue
        pages = [result['slides'][position] for position in positions]
        points = list(dict.fromkeys(text for page in pages
                                    for text in [page['title'], *page['content_points']]))
        goals = '；'.join(dict.fromkeys(page.get('visual_goal', '') for page in pages
                                      if page.get('visual_goal')))
        count = (len(points) + 7) // 8
        if count >= len(pages) or len(goals) > 160:
            continue
        refs = list(dict.fromkeys(ref for page in pages for ref in page['source_refs']))
        packed = []
        for offset in range(count):
            page = {**pages[0], 'title': units[unit_id]['title'],
                    'content_points': points[offset * 8:(offset + 1) * 8], 'source_refs': refs}
            if any('visual_kind' in original for original in pages):
                page.update(visual_kind='none', visual_goal=goals)
            packed.append(page)
        replacements[positions[0]] = packed
        removed.update(positions[1:])
    result['slides'] = [page for position, original in enumerate(result['slides'])
                        if position not in removed for page in replacements.get(position, [original])]
    return _renumber(result)


def _insert(outline, pages, unit_id, units):
    if len(outline['slides']) + len(pages) > 100:
        raise LLMError('详细教学补页将超过 100 页上限，请拆分资料或选择简洁概览；已保留原草稿')
    order = {unit['id']: index for index, unit in enumerate(units)}
    position = len(outline['slides'])
    for index, page in enumerate(outline['slides']):
        if page['slide_type'] in ('conclusion', 'thankyou') or (
                page['slide_type'] == 'content' and _bound(page, order) and
                order[page['learning_unit_ids'][0]] > order[unit_id]):
            position = index
            break
    outline['slides'][position:position] = copy.deepcopy(pages)
    _renumber(outline)


def _request_pages(planner, *, units, sources, template, options, page=None, capacity=4):
    """The response is a small page group, never a replacement of the whole outline."""
    from .planning import validate_outline
    from .outline_pipeline import normalize_outline
    allowed = {unit['id'] for unit in units}
    source_ids = {s['id'] for s in sources}
    selected_ids = (set(page.get('source_refs', [])) if page is not None else
                    {ref for unit in units for ref in unit['source_refs']})
    material = [s for s in sources if s['id'] in selected_ids]
    # Facts and objectives supply historical context; raw input stays bounded.
    if sum(len(s['text']) for s in material) > planner.max_source_chars:
        material = [{**s, 'text': ''} for s in material]
    prompt = local_outline_prompt(units=units, sources=material, template=template, options=options,
                                  visuals=planner.visuals, assets=planner.assets, capacity=capacity, page=page)
    # Bindings on a bad page are precisely the untrusted field being repaired.
    # Requiring all of them would invent extra pages for accidental extra IDs.
    expected = allowed if page is None else set()

    def validate_pages(value):
        raw = value.get('slides')
        if not isinstance(raw, list) or not 1 <= len(raw) <= capacity:
            raise ValueError(f'局部补页 slides 必须包含 1–{capacity} 页；不能返回整份大纲')
        pages = []
        for index, candidate in enumerate(raw, 1):
            if not isinstance(candidate, dict):
                raise ValueError(f'局部补页第 {index} 项必须是页面对象')
            item = {**candidate, 'index': index, 'slide_type': 'content'}
            if len(allowed) == 1:
                unit_id = units[0]['id']
                binding = item.get('learning_unit_ids')
                # The request supplies the only possible unit. Missing/empty
                # metadata and equivalent spellings are representational, not
                # evidence. An explicit different ID is never rebound.
                if (binding is None or binding == unit_id or
                        isinstance(binding, list) and all(ref == unit_id for ref in binding)):
                    item['learning_unit_ids'] = [unit_id]
            if not _bound(item, allowed):
                raise ValueError(f'局部补页第 {index} 项 learning_unit_ids 当前值：'
                    f'{json.dumps(item.get("learning_unit_ids"), ensure_ascii=False)}；'
                    f'必须且只可绑定一个本组 id，允许值：{json.dumps(sorted(allowed), ensure_ascii=False)}')
            if item.get('layout') in (None, 'cover', 'section', 'closing') and 'content' in template.get('available_layouts', ['content']):
                item['layout'] = 'content'
            pages.append(item)
        checked = validate_outline(normalize_outline({'title': '局部校验', 'slides': pages,
            'learning_units': units}, template), source_ids, template=template)
        for item in checked['slides']:
            if item['slide_type'] != 'content' or not _bound(item, allowed):
                raise ValueError('局部补页只能返回绑定本次一个单元的 content 页')
        covered = {item['learning_unit_ids'][0] for item in checked['slides']}
        if not expected <= covered:
            raise ValueError('局部补页遗漏要求的单元：' + ', '.join(sorted(expected - covered)))
        for unit in units:
            if unit['id'] in expected:
                refs = {ref for item in checked['slides'] if item['learning_unit_ids'] == [unit['id']]
                        for ref in item['source_refs']}
                if not set(unit['source_refs']) <= refs:
                    raise ValueError('局部补页遗漏单元来源：' + unit['id'] + '；必须覆盖 ' +
                                     json.dumps(unit['source_refs'], ensure_ascii=False))
        return {'slides': checked['slides']}

    def save_rejected(error, candidate=None, response=None):
        if planner.rejected_dir is None:
            return
        try:
            directory = Path(planner.rejected_dir)
            directory.mkdir(parents=True, exist_ok=True)
            record = {'status': 'rejected', 'stage': 'outline_local',
                      'prompt_version': LOCAL_OUTLINE_PROMPT_VERSION,
                      'allowed_unit_ids': sorted(allowed), 'error': str(error),
                      'error_type': type(error).__name__}
            if isinstance(error, LLMRateLimitError):
                record['retry_after'] = error.retry_after
            if candidate is not None:
                record['candidate'] = candidate
            if response is not None:
                record['response'] = response
            (directory / f'outline-local-{uuid.uuid4().hex[:12]}.json').write_text(
                json.dumps(record, ensure_ascii=False, indent=2), encoding='utf-8')
        except OSError:
            planner.progress('局部补页失败响应暂时无法保存，继续有界修复')

    def validate(value):
        try:
            return validate_pages(value)
        except (ValueError, TypeError) as error:
            save_rejected(error, candidate=value)
            raise

    client = planner.client
    call_options = {}
    if isinstance(client, LLMClient):
        config = replace(client.config, max_tokens=min(client.config.max_tokens, 2048),
            timeout=min(client.config.timeout, 90), retries=0,
            repair_retries=min(client.config.repair_retries, 1),
            reasoning_effort='low' if client.config.enable_reasoning else client.config.reasoning_effort)
        client = LLMClient(config, progress=planner.progress, heartbeat_interval=client.heartbeat_interval)
        call_options['max_recovery_tokens'] = 4096
    planner.progress('教学大纲局部补页：' + '、'.join(sorted(allowed)) +
                     '；仅返回受影响页，初始输出预算最多 2048 tokens（截断恢复最多 4096），连接/读取超时最多 90 秒')

    def generate(group_prompt):
        active_client, rate_retries, connection_retries, service_retries = client, 0, 0, 0
        while True:
            try:
                return active_client.generate_json(generation_system_prompt(), group_prompt, validate,
                    repair_prompt=local_outline_repair_prompt, **call_options)
            except LLMRateLimitError as error:
                save_rejected(error)
                if not isinstance(planner.client, LLMClient) or service_retries >= planner.client.config.retries:
                    raise
                planner.client.wait_for_rate_limit(error, rate_retries, scope='教学大纲局部补页')
                rate_retries += 1
                service_retries += 1
            except LLMConnectionError as error:
                save_rejected(error)
                if (not isinstance(planner.client, LLMClient) or service_retries >= planner.client.config.retries
                        or connection_retries >= 1):
                    raise
                # Respect the profile for one timeout retry without nesting
                # transport retries or widening this group's output budget.
                retry_config = replace(config, timeout=planner.client.config.timeout, retries=0)
                active_client = LLMClient(retry_config, progress=planner.progress,
                                          heartbeat_interval=client.heartbeat_interval)
                connection_retries += 1
                service_retries += 1
                planner.progress(f'局部补页连接或响应超时：仅重试本组一次，使用配置超时 {retry_config.timeout:g} 秒；'
                                 '保留其他页面，输出上限不变，不叠加服务重试')

    try:
        return generate(prompt)['slides']
    except LLMStructuredOutputError as error:
        save_rejected(error, response=error.content)
        planner.progress('局部补页校验未通过，备用错误恢复仍只处理本组页面')
        try:
            recovered = local_outline_recovery_prompt(original_prompt=prompt, content=error.content, errors=error.errors)
            return generate(recovered)['slides']
        except LLMError as failed:
            if isinstance(failed, LLMStructuredOutputError):
                save_rejected(failed, response=failed.content)
            # Do not let the outer full-outline call start another recovery loop.
            raise LLMError(f'教学大纲局部补页恢复失败，已保留待修草稿：{failed}') from None


def repair_outline_coverage(planner, candidate, *, previous_outline, learning_units, sources, template, options,
                            draft_ready=None):
    from .planning import _text, validate_outline, validate_learning_units
    if options.get('slide_count') is not None or options.get('outline_detail', 'detailed') != 'detailed':
        return candidate
    result = copy.deepcopy(candidate)
    result['learning_units'] = copy.deepcopy(learning_units)
    units = {unit['id']: unit for unit in learning_units}
    source_ids = {s['id'] for s in sources}
    # Leave ordinary schema errors to the existing JSON repair path. Removing
    # bindings for this check does not accept them; they are repaired below.
    schema = copy.deepcopy(result)
    for page in schema.get('slides', []):
        if isinstance(page, dict) and page.get('slide_type') == 'content':
            page.pop('learning_unit_ids', None)
    try:
        if schema.get('slides') == []:
            # All old content pages may legitimately be invalidated by revised
            # units. An empty draft is allowed here, never in the final output.
            _text(schema.get('title'), 'title', maximum=150)
            validate_learning_units(schema['learning_units'], source_ids)
        else:
            validate_outline(schema, source_ids, template=template)
    except (ValueError, TypeError, KeyError):
        return candidate
    # Fix malformed bindings before counting missing units, so we do not add a
    # second page for a task already present in an unbound or multi-task page.
    for position in reversed(range(len(result['slides']))):
        page = result['slides'][position]
        if page['slide_type'] == 'content' and not _bound(page, units):
            refs = page.get('learning_unit_ids')
            relevant = ([units[ref] for ref in dict.fromkeys(refs)] if isinstance(refs, list) and refs
                        and all(isinstance(ref, str) and ref in units for ref in refs) else learning_units)
            replacements = _request_pages(planner, units=relevant, sources=sources,
                template=template, options=options, page=page,
                capacity=min(4, 101 - len(result['slides'])))
            result['slides'][position:position + 1] = replacements
            _renumber(result)
            if draft_ready:
                draft_ready(copy.deepcopy(result))
    covered = {page['learning_unit_ids'][0] for page in result['slides'] if page['slide_type'] == 'content'}
    def reserve_pages(count):
        nonlocal result
        if len(result['slides']) + count <= 100:
            return
        before = len(result['slides'])
        result = _compact_text_pages(result, units)
        if len(result['slides']) < before:
            planner.progress(f'大纲页数预算恢复：同一单元的文字页由 {before} 页整理为 '
                             f'{len(result["slides"])} 页；保留全部原要点、标题和来源，'
                             f'为待补内容预留 {count} 张页面')
            if draft_ready:
                draft_ready(copy.deepcopy(result))
        if len(result['slides']) + count > 100:
            raise LLMError('详细教学保留全部现有内容并覆盖待补单元仍超过 100 页上限，'
                           '无法无损整理；请拆分资料或选择简洁概览；已保留原草稿')
    reserve_pages(sum(unit['id'] not in covered for unit in learning_units))
    old_units = {unit['id']: unit for unit in (previous_outline or {}).get('learning_units', [])}
    for unit in learning_units:
        unit_id = unit['id']
        if unit_id in covered:
            continue
        if len(result['slides']) >= 100:
            raise LLMError('详细教学补页将超过 100 页上限，请拆分资料或选择简洁概览；已保留原草稿')
        old_pages = [copy.deepcopy(page) for page in (previous_outline or {}).get('slides', [])
                     if page.get('slide_type') == 'content' and page.get('learning_unit_ids') == [unit_id]]
        if old_units.get(unit_id) == unit and old_pages:
            try:
                validate_outline(_renumber({'title': '旧页复核', 'slides': old_pages,
                    'learning_units': learning_units}), source_ids, template=template)
            except (ValueError, TypeError, KeyError):
                old_pages = []
        else:
            old_pages = []
        if old_pages:
            remaining = sum(item['id'] not in covered and item['id'] != unit_id
                            for item in learning_units)
            if len(result['slides']) + len(old_pages) + remaining > 100:
                old_pages = _compact_text_pages({'slides': old_pages}, units)['slides']
            reserve_pages(len(old_pages) + remaining)
            planner.progress(f'大纲覆盖恢复：{unit_id} 丢失，恢复上轮 {len(old_pages)} 张已校验页面，无需请求模型')
            pages = old_pages
        else:
            pages = _request_pages(planner, units=[unit], sources=sources, template=template,
                options=options, capacity=1)
        _insert(result, pages, unit_id, learning_units)
        covered.add(unit_id)
        if draft_ready:
            draft_ready(copy.deepcopy(result))
    validate_outline(result, source_ids, template=template)
    validate_unit_coverage(result, required=True)
    return result
