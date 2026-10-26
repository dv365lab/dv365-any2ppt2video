"""The same effective page text limits for model prompts and validation."""

# Planning fields preserve evidence for later authoring; they are not rendered
# directly. Visible titles, bullets and diagram labels keep their own limits.
OUTLINE_POINT_CHARS = 500
OUTLINE_VISUAL_GOAL_CHARS = 500


def image_reflow_rules(limits):
    return (
        f"image 页 bullets 最多 {limits['max_bullets']} 条、每条最多 {limits['bullet_chars']} 字符，"
        'visual.caption 最多 80 字符；要点与图注可以联动重排，保留原图主题及全部独立事实。'
        '要点已满时不要继续把英文名称枚举挤进同一条；用准确中文称谓组织读图要点，'
        '将必要的完整英文名称及其中文对应关系移入图注，或在条数允许时拆分、合并相关短句。'
        '接口编号、对象归属、数字精度、单位、位宽与常量位必须保持一致，'
        '代码和位值字面量逐字保留，不截断单词、不发明缩写、不删除独立事实。'
        '不要只列原文标签或重复图中全部英文；凝练同义表达，提交前逐字符检查两处容量。'
    )


def comparison_reflow_rules():
    return (
        'comparison 的 visual.columns 恰好两栏，每栏 items 为 1–3 条、每条最多 28 字符，'
        '栏标题最多 16 字符；凝练时建议每条控制在 22 字符内预留余量。'
        '要点超过三项时，按相同维度对齐两栏并合并相关项，或把完整的比较事实移到同页 '
        'visual.caption（图注，最多 80 字符）与 bullets（辅助要点，最多两条、每条最多 40 字符）；'
        '两侧对象、否定、条件、数字和单位须保持明确，不能删除第四项或任何独立事实来满足条数。'
        '长英文术语可在栏内用准确中文表达，并将完整英文与中文对应关系放入图注；'
        '不能截断单词或发明缩写，保留全部已确认事实，不只保留泛泛的介绍性要点。'
        '四个比较维度不等于四条 items：每栏仍最多三条，第四维度可作为带双方对象的辅助要点。'
        '结构示例（不是新增事实）：'
        '{"bullets":["对象A的第四项事实；对象B的第四项事实"],'
        '"visual":{"caption":"必要的术语对应与条件",'
        '"columns":[{"title":"对象A","items":["第一项","第二项","第三项"]},'
        '{"title":"对象B","items":["第一项","第二项","第三项"]}]}}。'
    )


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
