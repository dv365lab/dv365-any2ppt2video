"""Prepare large outlines for bounded, unit-local additions and revisions."""
from __future__ import annotations

import copy


def _unit_map(units):
    if not isinstance(units, list) or not 1 <= len(units) <= 100:
        raise ValueError('增量大纲需要包含 1–100 个单元的台账')
    result = {}
    for unit in units:
        if (not isinstance(unit, dict) or not isinstance(unit.get('id'), str)
                or not unit['id'].strip() or unit['id'] in result):
            raise ValueError('增量大纲的讲解单元必须具有唯一文本 id')
        result[unit['id']] = unit
    return result


def is_incremental_outline(previous_outline, learning_units, *, detail, slide_count):
    """Use local updates once a validated automatic teaching outline grows large.

    The caller validates source authority separately; the inferred source set
    here only checks that the old outline has the required artifact structure.
    """
    if detail != 'detailed' or slide_count is not None or not isinstance(previous_outline, dict):
        return False
    from .outline_detail import validate_unit_coverage
    from .planning import validate_outline
    try:
        _unit_map(previous_outline.get('learning_units'))
        _unit_map(learning_units)
        slides = previous_outline.get('slides')
        if not isinstance(slides, list) or not slides or not all(isinstance(page, dict) for page in slides):
            return False
        source_ids = {ref for item in [*slides, *previous_outline['learning_units']]
                      for ref in item.get('source_refs', [])}
        checked = validate_outline(previous_outline, source_ids)
        validate_unit_coverage(checked, required=True)
    except (ValueError, TypeError, KeyError):
        return False
    return len(slides) >= 12 or len(learning_units) >= 12


def prepare_incremental_outline(previous_outline, learning_units):
    """Copy verified pages, invalidating only those tied to revised old units.

    New and revised units are filled by the existing local coverage repair.
    Ambiguous bindings are left intact for that repair instead of being deleted
    or silently assigned to a different unit. The full dictionaries are compared
    so changes to titles, objectives and facts invalidate old pages. A unit
    that only gains sources (for example a repeated slide) keeps its pages and
    the new sources are appended to them.
    """
    if (not isinstance(previous_outline, dict) or not isinstance(previous_outline.get('slides'), list)
            or not all(isinstance(page, dict) for page in previous_outline['slides'])):
        raise ValueError('增量更新需要有效的上轮大纲')
    old_units = _unit_map(previous_outline.get('learning_units'))
    new_units = _unit_map(learning_units)
    removed = old_units.keys() - new_units.keys()
    if removed:
        raise ValueError('累计台账不能丢失已有单元：' + ', '.join(sorted(removed)))
    changed, added = set(), {}
    for unit_id, old_unit in old_units.items():
        new_unit = new_units[unit_id]
        if old_unit == new_unit:
            continue
        old_refs, new_refs = old_unit.get('source_refs'), new_unit.get('source_refs')
        if ({k: v for k, v in old_unit.items() if k != 'source_refs'} ==
                {k: v for k, v in new_unit.items() if k != 'source_refs'}
                and isinstance(old_refs, list) and isinstance(new_refs, list) and set(old_refs) <= set(new_refs)):
            added[unit_id] = [ref for ref in new_refs if ref not in old_refs]
        else:
            changed.add(unit_id)
    result = copy.deepcopy(previous_outline)
    result['learning_units'] = copy.deepcopy(learning_units)
    retained = []
    for page in result['slides']:
        refs = page.get('learning_unit_ids')
        bound = (page.get('slide_type') == 'content' and isinstance(refs, list) and len(refs) == 1
                 and isinstance(refs[0], str))
        if bound and refs[0] in changed:
            continue
        if bound and refs[0] in added and isinstance(page.get('source_refs'), list):
            page['source_refs'] += [ref for ref in added[refs[0]] if ref not in page['source_refs']]
        page['index'] = len(retained) + 1
        retained.append(page)
    result['slides'] = retained
    return result
