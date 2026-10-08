"""The same effective page text limits for model prompts and validation."""


def page_text_limits(layout, visual_kind, template=None):
    limits = dict((template or {}).get('limits', {}))
    limits.update(limits.get('layout_limits', {}).get(layout, {}))
    if 'bullet_chars_total' not in limits and f'{layout}_bullet_chars_total' in limits:
        limits['bullet_chars_total'] = limits[f'{layout}_bullet_chars_total']
    illustrated = visual_kind not in (None, 'none')
    limits['title_chars'] = min(100, limits.get('title_chars', 100))
    limits['subtitle_chars'] = min(26 if illustrated else 200, limits.get('subtitle_chars', 200))
    limits['min_bullets'] = 0 if illustrated or layout in {'cover', 'section', 'closing', 'two_column'} else 1
    limits['max_bullets'] = min(2 if illustrated else 6, limits.get('max_bullets', 6))
    limits['bullet_chars'] = min(40 if illustrated else 180, limits.get('bullet_chars', 180))
    return limits
