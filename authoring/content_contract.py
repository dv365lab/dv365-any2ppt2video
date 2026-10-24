"""The same effective page text limits for model prompts and validation."""


def page_text_limits(layout, visual_kind, template=None):
    limits = dict((template or {}).get('limits', {}))
    limits.update(limits.get('layout_limits', {}).get(layout, {}))
    if 'bullet_chars_total' not in limits and f'{layout}_bullet_chars_total' in limits:
        limits['bullet_chars_total'] = limits[f'{layout}_bullet_chars_total']
    illustrated = visual_kind not in (None, 'none')
    # An image page pairs the picture with a side/bottom explanation panel.
    bullets, chars = (4, 46) if visual_kind == 'image' else (2, 40) if illustrated else (6, 180)
    limits['title_chars'] = min(100, limits.get('title_chars', 100))
    limits['subtitle_chars'] = min(26 if illustrated else 200, limits.get('subtitle_chars', 200))
    limits['min_bullets'] = 0 if illustrated or layout in {'cover', 'section', 'closing', 'two_column'} else 1
    limits['max_bullets'] = min(bullets, limits.get('max_bullets', 6))
    limits['bullet_chars'] = min(chars, limits.get('bullet_chars', 180))
    return limits


def normalize_outline_layout(page, template=None):
    """Use a content layout when confirmed conclusions exceed a short ending."""
    if (not isinstance(page, dict) or not template
            or page.get('layout') != 'closing' or page.get('slide_type') != 'conclusion'
            or 'content' not in (template.get('available_layouts') or ())):
        return page
    points = page.get('content_points')
    if not isinstance(points, list) or not points or any(not isinstance(point, str) for point in points):
        return page
    limits = page_text_limits('closing', page.get('visual_kind'), template)
    planned_chars = len(' · '.join(point.strip() for point in points))
    if any(limits.get(key) is not None and planned_chars > limits[key]
           for key in ('bullet_chars_total', 'subtitle_and_bullets_chars_total')):
        return {**page, 'layout': 'content'}
    return page
