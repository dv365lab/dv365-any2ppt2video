"""Locate complete structural figures on PDF pages and crop them faithfully.

Geometry is deterministic and model-free; a vision model only reads the crops
later (see ``figure_reading``). The approach is general rather than tuned to a
single deck:

* Progressive builds: a page whose visible content is preserved by the next
  page is an earlier animation step of that page, so only the final, complete
  frame of each chain is analysed.
* Figure regions: foreground connected components are split into graphic seeds
  (boxes, filled cells, rules, long connectors) and text runs. Nearby seeds are
  clustered, short labels around them are attached, aligned sub-figures (for
  example stacked examples or left/right comparisons) are merged, and prose
  paragraphs are kept out of the figure.
* Cleanup: isolated footer logos/page counters are confirmed from repeated
  corner positions or a footer-number/logo pair before figure detection.
  Prose bullets remain with their paragraphs; prose inside a rectangular crop
  and small laser-pointer dots are removed without changing diagram pixels.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import io

from PIL import Image, ImageChops, ImageDraw

FIGURE_GEOMETRY_VERSION = 3
_FOREGROUND_THRESHOLD = 28
_MAX_ANALYSIS_WIDTH = 1600


@dataclass
class Component:
    box: tuple[int, int, int, int]
    area: int
    runs: list[tuple[int, int, int]] = field(default_factory=list, repr=False)

    @property
    def width(self):
        return self.box[2] - self.box[0]

    @property
    def height(self):
        return self.box[3] - self.box[1]


@dataclass
class TextGroup:
    box: tuple[int, int, int, int]
    components: list[Component]
    prose: bool = False
    attached: bool = False


@dataclass
class FigureRegion:
    box: tuple[int, int, int, int]
    seed_box: tuple[int, int, int, int]
    erase: list[tuple[int, int, int, int]] = field(default_factory=list)
    canvas_box: tuple[int, int, int, int] | None = None


def _union(a, b):
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def _gaps(a, b):
    dx = max(0, max(a[0], b[0]) - min(a[2], b[2]))
    dy = max(0, max(a[1], b[1]) - min(a[3], b[3]))
    return dx, dy


def _overlap(a0, a1, b0, b1):
    return max(0, min(a1, b1) - max(a0, b0))


def _intersects(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _inside(inner, outer, margin=0):
    return (inner[0] >= outer[0] - margin and inner[1] >= outer[1] - margin
            and inner[2] <= outer[2] + margin and inner[3] <= outer[3] + margin)


def _area(box):
    return max(0, box[2] - box[0]) * max(0, box[3] - box[1])


def background_color(image):
    """Dominant page color, or None when the page has no uniform background."""
    small = image.convert('RGB').resize((min(320, image.width), max(1, round(image.height * min(320, image.width) / image.width))))
    data = small.tobytes()
    pixels = list(zip(data[0::3], data[1::3], data[2::3]))
    counts = Counter((r // 16, g // 16, b // 16) for r, g, b in pixels)
    (key, count), = counts.most_common(1)
    if count < .35 * len(pixels):
        return None
    members = [pixel for pixel in pixels if (pixel[0] // 16, pixel[1] // 16, pixel[2] // 16) == key]
    return tuple(sorted(channel)[len(channel) // 2] for channel in zip(*members))


def foreground_mask(image, background, threshold=_FOREGROUND_THRESHOLD):
    rgb = image.convert('RGB')
    difference = ImageChops.difference(rgb, Image.new('RGB', rgb.size, background))
    red, green, blue = difference.split()
    strongest = ImageChops.lighter(ImageChops.lighter(red, green), blue)
    return strongest.point(lambda value: 255 if value > threshold else 0)


def connected_components(mask):
    """8-connected components from a 0/255 mask using run-length union-find."""
    width, height = mask.size
    data = mask.tobytes()
    parent, boxes, runs = [], [], []

    def find(label):
        while parent[label] != label:
            parent[label] = parent[parent[label]]
            label = parent[label]
        return label

    previous = []
    for y in range(height):
        row = data[y * width:(y + 1) * width]
        current, pointer = [], 0
        x = row.find(255)
        while x != -1:
            end = row.find(0, x)
            if end == -1:
                end = width
            while pointer < len(previous) and previous[pointer][1] < x:
                pointer += 1
            label, k = -1, pointer
            while k < len(previous) and previous[k][0] <= end:
                other = find(previous[k][2])
                if label == -1:
                    label = other
                elif other != label:
                    parent[other] = label
                k += 1
            if label == -1:
                label = len(parent)
                parent.append(label)
                boxes.append(None)
            current.append((x, end, label))
            runs.append((y, x, end, label))
            x = row.find(255, end) if end < width else -1
        previous = current
    components = {}
    for y, x0, x1, label in runs:
        root = find(label)
        item = components.get(root)
        if item is None:
            components[root] = item = [x0, y, x1, y + 1, 0, []]
        item[0], item[1] = min(item[0], x0), min(item[1], y)
        item[2], item[3] = max(item[2], x1), max(item[3], y + 1)
        item[4] += x1 - x0
        item[5].append((y, x0, x1))
    return [Component((v[0], v[1], v[2], v[3]), v[4], v[5]) for v in components.values()]


def _is_seed(component, width, height):
    w, h = component.width, component.height
    fill = component.area / max(1, w * h)
    thin = min(w, h) <= max(2, .008 * max(width, height))
    if thin and max(w, h) >= .05 * width:
        return True  # rules, table borders and connectors
    if h >= .035 * height and w >= .035 * width and (fill >= .8 or (fill <= .25 and h >= .08 * height and w >= .08 * width)):
        return True  # filled cells/boxes and outlined frames
    if h >= .12 * height and w >= .04 * width:
        return True  # tall graphics such as grids or waveforms
    return w >= .12 * width and h >= .09 * height


def _is_decoration(component, width, height):
    w, h = component.width, component.height
    x0, y0, x1, y1 = component.box
    touches = x0 <= .01 * width or y0 <= .01 * height or x1 >= .99 * width or y1 >= .99 * height
    thin = min(w, h) <= max(3, .012 * max(width, height))
    if thin and w >= .55 * width:
        return True  # title underline or page rule
    if _area(component.box) >= .6 * width * height:
        return True  # frame or full-page background panel
    return touches and (w >= .5 * width or h >= .5 * height)


def _text_groups(components):
    items = sorted(components, key=lambda c: c.box[0])
    parent = list(range(len(items)))

    def find(index):
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    tallest = max((c.height for c in items), default=0)
    for i, a in enumerate(items):
        for j in range(i + 1, len(items)):
            b = items[j]
            if b.box[0] > a.box[2] + tallest:
                break
            height = max(a.height, b.height)
            if b.box[0] - a.box[2] > .9 * height:
                continue
            if _overlap(a.box[1], a.box[3], b.box[1], b.box[3]) < .3 * min(a.height, b.height):
                continue
            # A tall connector is not a letter of the adjacent word.
            if max(a.height, b.height) > 3.2 * max(4, min(a.height, b.height)) and min(a.height, b.height) > 4:
                continue
            parent[find(j)] = find(i)
    grouped = {}
    for index, component in enumerate(items):
        grouped.setdefault(find(index), []).append(component)
    groups = []
    for members in grouped.values():
        box = members[0].box
        for member in members[1:]:
            box = _union(box, member.box)
        groups.append(TextGroup(box, members))
    # i/j dots and punctuation marks can miss every neighbour's vertical span;
    # fold such specks into the word or line that encloses them.
    words = [group for group in groups if group.box[3] - group.box[1] > 8 or group.box[2] - group.box[0] > 8]
    word_ids = {id(group) for group in words}
    kept = []
    for group in groups:
        if id(group) in word_ids:
            kept.append(group)
            continue
        h = group.box[3] - group.box[1]
        host = next((word for word in words if _inside(group.box, (word.box[0], word.box[1] - 2 * h,
                                                                  word.box[2], word.box[3] + h))), None)
        if host is None:
            kept.append(group)
        else:
            host.components.extend(group.components)
            host.box = _union(host.box, group.box)
    return kept


def _mark_prose(groups, width, height):
    """Paragraph lines are wide; wrapped bullet tails align under such a line."""
    for group in groups:
        h = group.box[3] - group.box[1]
        group.prose = (group.box[2] - group.box[0] >= .3 * width and .01 * height <= h <= .08 * height)
    changed = True
    while changed:
        changed = False
        for group in groups:
            if group.prose:
                continue
            h = group.box[3] - group.box[1]
            for line in groups:
                if not line.prose:
                    continue
                lh = line.box[3] - line.box[1]
                below = 0 < group.box[1] - line.box[1] <= 2.4 * max(lh, h)
                aligned = line.box[0] - .01 * width <= group.box[0] <= line.box[0] + .045 * width
                if below and aligned and abs(h - lh) <= .45 * max(h, lh):
                    group.prose = changed = True
                    break
    # A bullet's small square/dot can be too far from its text to form one
    # connected text group. Keep it with that paragraph, not with the diagram.
    lines = [group for group in groups if group.prose]
    for group in groups:
        w, h = group.box[2] - group.box[0], group.box[3] - group.box[1]
        if group.prose or not (0 < w <= .015 * width and 0 < h <= .025 * height
                               and .5 <= w / h <= 1.8):
            continue
        if any(0 <= line.box[0] - group.box[2] <= 2.2 * (line.box[3] - line.box[1])
               and _overlap(group.box[1], group.box[3], line.box[1], line.box[3]) >= .5 * h
               for line in lines):
            group.prose = True


def _prose_between(a, b, groups):
    gap = _union(a, b)
    if _gaps(a, b)[0] == 0:  # stacked vertically
        top, bottom = (a, b) if a[1] <= b[1] else (b, a)
        gap = (max(a[0], b[0]), top[3], min(a[2], b[2]), bottom[1])
    else:
        left, right = (a, b) if a[0] <= b[0] else (b, a)
        gap = (left[2], max(a[1], b[1]), right[0], min(a[3], b[3]))
    return any(group.prose and _intersects(group.box, gap) for group in groups)


def detect_figures(image, *, max_figures=3):
    """Return complete figure regions in reading order for one page image."""
    image = image.convert('RGB')
    background = background_color(image)
    if background is None:
        return []
    scale = min(1.0, _MAX_ANALYSIS_WIDTH / image.width)
    analysed = image if scale == 1 else image.resize((round(image.width * scale), round(image.height * scale)), Image.Resampling.BOX)
    width, height = analysed.size
    components = [c for c in connected_components(foreground_mask(analysed, background)) if c.area >= 3]
    seeds, texts = [], []
    for component in components:
        if _is_seed(component, width, height):
            if not _is_decoration(component, width, height):
                seeds.append(component)
        elif component.width <= .2 * width and component.height <= .1 * height:
            texts.append(component)
    # A detached terminal/output panel is text evidence, not part of a nearby
    # structure diagram. Connected dark nodes remain one component with that graph.
    def output_panel(component):
        if not (component.box[0] < .4 * width and component.box[1] > .55 * height
                and component.width >= .12 * width and component.height >= .06 * height
                and component.area >= .9 * _area(component.box)):
            return False
        color = analysed.getpixel((component.box[0] + 3, component.box[1] + 3))
        return (max(color) < 70 and any(other is not component and other.width >= .3 * width
                and other.height >= .25 * height for other in seeds))
    output_panels = [component for component in seeds if output_panel(component)]
    seeds = [component for component in seeds if component not in output_panels]
    if not seeds:
        return []
    groups = _text_groups(texts)
    _mark_prose(groups, width, height)
    structure = Image.new('L', (width, height), 0)
    structure_draw = ImageDraw.Draw(structure)
    for seed in seeds:
        for y, x0, x1 in seed.runs:
            structure_draw.line((x0, y, x1 - 1, y), fill=255)
    # Preserve text enclosed by an actual table/node, rather than by the huge
    # bounding rectangle of several boxes connected by an arrow.
    for space in connected_components(ImageChops.invert(structure)):
        if space.box[0] == 0 or space.box[1] == 0 or space.box[2] == width or space.box[3] == height:
            continue
        for y, x0, x1 in space.runs:
            structure_draw.line((x0, y, x1 - 1, y), fill=255)
    def in_structure(group):
        x0, y0, x1, y1 = group.box
        cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
        return any(0 <= y < height and structure.getpixel((cx, y)) for y in
                   (cy, max(0, y0 - 3), min(height - 1, y1 + 3)))
    for group in groups:
        if group.prose or in_structure(group):
            continue
        # Short introductory bullet lines above a wide table are still prose.
        if group.box[2] - group.box[0] >= .1 * width:
            for marker in texts:
                if (marker.box[0] < .12 * width and marker.width <= .015 * width
                        and marker.height <= .025 * height and .5 <= marker.width / marker.height <= 1.8
                        and 0 <= group.box[0] - marker.box[2] <= 2.2 * (group.box[3] - group.box[1])
                        and _overlap(group.box[1], group.box[3], marker.box[1], marker.box[3]) >= .5 * marker.height):
                    group.prose = True
                    break
        # Grey monospace code above a detached console panel is page text,
        # not an annotation belonging to the structure diagram on its right.
        if output_panels and group.box[2] < min(seed.box[0] for seed in seeds):
            aligned = any(group.box[0] >= panel.box[0] - .04 * width
                          and group.box[2] <= panel.box[2] + .2 * width
                          and group.box[3] <= panel.box[1] for panel in output_panels)
            samples = [analysed.getpixel(((x0 + x1 - 1) // 2, y))
                       for component in group.components for y, x0, x1 in component.runs[::3]]
            if aligned and samples and sum(80 <= min(color) <= 210 and max(color) - min(color) <= 12
                                           for color in samples) >= .7 * len(samples):
                group.prose = True

    clusters = [{'box': seed.box, 'seeds': [seed]} for seed in seeds]

    def merge_close():
        merged = True
        while merged:
            merged = False
            for i in range(len(clusters)):
                for j in range(i + 1, len(clusters)):
                    a, b = clusters[i]['box'], clusters[j]['box']
                    dx, dy = _gaps(a, b)
                    close = dx <= .03 * width and dy <= .04 * height
                    side = (dy == 0 and dx <= .12 * width and
                            _overlap(a[1], a[3], b[1], b[3]) >= .5 * min(a[3] - a[1], b[3] - b[1]))
                    stacked = (dx == 0 and dy <= .12 * height and
                               _overlap(a[0], a[2], b[0], b[2]) >= .5 * min(a[2] - a[0], b[2] - b[0]))
                    if close or ((side or stacked) and not _prose_between(a, b, groups)):
                        clusters[i]['box'] = _union(a, b)
                        clusters[i]['seeds'] += clusters[j]['seeds']
                        del clusters[j]
                        merged = True
                        break
                if merged:
                    break

    merge_close()
    for _ in range(12):
        changed = False
        for group in groups:
            if group.attached or group.prose:
                continue
            gx0, gy0, gx1, gy1 = group.box
            cx, cy = (gx0 + gx1) / 2, (gy0 + gy1) / 2
            for cluster in clusters:
                seed_box = cluster['seeds'][0].box
                for seed in cluster['seeds'][1:]:
                    seed_box = _union(seed_box, seed.box)
                x0, y0, x1, y1 = seed_box
                dx, dy = _gaps(group.box, seed_box)
                inside = _inside(group.box, seed_box, .01 * width)
                beside = y0 - .02 * height <= cy <= y1 + .02 * height and dx <= .15 * width
                around = x0 - .02 * width <= cx <= x1 + .02 * width and dy <= .06 * height
                if inside or beside or around:
                    group.attached = changed = True
                    cluster['box'] = _union(cluster['box'], group.box)
                    break
        before = len(clusters)
        merge_close()
        if not changed and len(clusters) == before:
            break

    regions = []
    for cluster in clusters:
        x0, y0, x1, y1 = cluster['box']
        w, h = x1 - x0, y1 - y0
        if w < .15 * width or h < .1 * height or w * h < .025 * width * height:
            continue
        seed_box = cluster['seeds'][0].box
        for seed in cluster['seeds'][1:]:
            seed_box = _union(seed_box, seed.box)
        pad = max(6, round(.015 * width))
        crop = (max(0, x0 - pad), max(0, y0 - pad), min(width, x1 + pad), min(height, y1 + pad))
        erase = [group.box for group in groups if not group.attached and _intersects(group.box, crop)
                 and not in_structure(group)]
        regions.append(FigureRegion(crop, seed_box, erase))
    regions.sort(key=lambda region: -_area(region.box))
    regions = regions[:max_figures]
    regions.sort(key=lambda region: (region.box[1] // max(1, height // 12), region.box[0]))
    if scale != 1:
        def scaled(box):
            return (max(0, int(box[0] / scale)), max(0, int(box[1] / scale)),
                    min(image.width, int(round(box[2] / scale + .5))), min(image.height, int(round(box[3] / scale + .5))))
        regions = [FigureRegion(scaled(r.box), scaled(r.seed_box), [scaled(box) for box in r.erase]) for r in regions]
    return regions


def _pointer_candidates(image):
    """Small, solid, isolated crimson dots with a pink glow (presenter laser pointers).

    Crimson means blue is not below green, which keeps orange fills and their
    anti-aliased edges out. Red text is rejected because letters have
    neighbours of the same color; a pointer dot stands alone.
    """
    rgb = image.convert('RGB')
    width, height = rgb.size
    pixels = rgb.load()
    red, green, blue = rgb.split()
    mask = red.point(lambda v: 255 if v >= 140 else 0)
    for condition in (ImageChops.subtract(red, green).point(lambda v: 255 if v >= 60 else 0),
                      ImageChops.subtract(red, blue).point(lambda v: 255 if v >= 50 else 0),
                      ImageChops.subtract(green, blue).point(lambda v: 255 if v <= 6 else 0)):
        mask = ImageChops.multiply(mask, condition)
    found = []
    smallest, largest = max(4, round(.004 * width)), max(10, round(.02 * max(width, height)))
    for component in connected_components(mask):
        w, h = component.width, component.height
        if not (smallest <= w <= largest and smallest <= h <= largest and .6 <= w / h <= 1.7):
            continue
        if component.area / (w * h) < .6:
            continue
        greens = [pixels[x, y][1] for y, a, b in component.runs for x in range(a, b)]
        if min(greens) >= 90:
            continue  # no saturated core: a pale pink detail, not a pointer
        if sum(1 for g in greens if g >= 110) < .4 * len(greens):
            continue  # a solid red marker or bullet only has a thin anti-aliased rim, not a glow
        x0, y0, x1, y1 = component.box
        reach = max(w, h) * 2
        window = (max(0, x0 - reach), max(0, y0 - reach), min(width, x1 + reach), min(height, y1 + reach))
        neighbours = mask.crop(window).histogram()[255] - component.area
        if neighbours <= .1 * component.area:
            found.append(component.box)
    return found


def _fill(image, box, margin=3):
    """Directional interpolation that keeps lines crossing the removed dot straight."""
    width, height = image.size
    x0, y0 = max(0, box[0] - margin), max(0, box[1] - margin)
    x1, y1 = min(width, box[2] + margin), min(height, box[3] + margin)
    pixels = image.load()
    inside = {(x, y) for x in range(x0, x1) for y in range(y0, y1)}

    def probe(x, y, dx, dy):
        distance = 0
        while (x, y) in inside:
            x, y, distance = x + dx, y + dy, distance + 1
        if not (0 <= x < width and 0 <= y < height):
            return None
        return pixels[x, y], distance

    updates = {}
    for x, y in inside:
        pairs = []
        for (dx, dy) in ((1, 0), (0, 1)):
            first, second = probe(x, y, -dx, -dy), probe(x, y, dx, dy)
            if first and second:
                difference = sum(abs(a - b) for a, b in zip(first[0], second[0]))
                total = first[1] + second[1]
                color = tuple(round((a * second[1] + b * first[1]) / total) for a, b in zip(first[0], second[0]))
                pairs.append((difference, color))
            elif first or second:
                pairs.append((10 ** 6, (first or second)[0]))
        if pairs:
            updates[x, y] = min(pairs)[1]
    for position, color in updates.items():
        pixels[position] = color


def remove_pointer_dots(image):
    """Return (image, count) with laser-pointer dots painted out."""
    result = image.convert('RGB').copy()
    boxes = _pointer_candidates(result)
    for box in boxes:
        # The soft glow extends beyond the saturated, pink core.
        _fill(result, box, margin=max(3, round(max(box[2] - box[0], box[3] - box[1]) * .6)))
    return result, len(boxes)


def crop_figure(image, region, background=None):
    """Crop a region, erase neighbouring prose inside it and remove pointer dots."""
    image = image.convert('RGB')
    background = background or background_color(image) or (255, 255, 255)
    crop = image.crop(region.box)
    draw = ImageDraw.Draw(crop)
    ox, oy = region.box[0], region.box[1]
    for box in region.erase:
        draw.rectangle((box[0] - ox - 2, box[1] - oy - 2, box[2] - ox + 1, box[3] - oy + 1), fill=background)
    cleaned, _count = remove_pointer_dots(crop)
    if region.erase:
        # Erased prose leaves blank margins; keep only the figure plus padding.
        content = foreground_mask(cleaned, background).getbbox()
        if content:
            pad = max(6, round(.015 * image.width))
            cleaned = cleaned.crop((max(0, content[0] - pad), max(0, content[1] - pad),
                                    min(cleaned.width, content[2] + pad), min(cleaned.height, content[3] + pad)))
    return cleaned


def png_bytes(image):
    stream = io.BytesIO()
    image.save(stream, format='PNG', optimize=True)
    return stream.getvalue()


# --------------------------------------------------------------------------- PDF


def _thumbnail(page, width=320):
    import pymupdf as fitz
    zoom = width / max(1, page.rect.width)
    pixmap = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
    return Image.frombytes('RGB', (pixmap.width, pixmap.height), pixmap.samples)


def _footer_candidates(image):
    """Small, detached page-corner marks, never graphics connected to the figure."""
    background = background_color(image)
    if background is None:
        return []
    width, height = image.size
    mask = foreground_mask(image, background)
    components = [c for c in connected_components(mask) if c.area >= 2]
    def corner(box):
        x0, y0, x1, y1 = box
        return (y0 >= .9 * height and y1 - y0 <= .09 * height and x1 - x0 <= .14 * width
                and (x1 <= .22 * width or x0 >= .78 * width))
    footers = [c for c in components if corner(c.box)]
    core = [c for c in components if not corner(c.box) and _is_seed(c, width, height)
            and not _is_decoration(c, width, height)]
    candidates = []
    for group in _text_groups(footers):
        if not corner(group.box):
            continue
        # A detached label next to a real node/connector still belongs to it.
        near = (group.box[0] - .035 * width, group.box[1] - .04 * height,
                group.box[2] + .035 * width, group.box[3] + .04 * height)
        near_figure = any(_intersects(component.box, near) and any(
                near[1] <= y < near[3] and x0 < near[2] and x1 > near[0]
                for y, x0, x1 in component.runs) for component in core)
        x0, y0, x1, y1 = group.box
        kind = 'graphic' if y1 - y0 >= .03 * height else 'text'
        if kind == 'text' and (y0 < .94 * height or y1 - y0 < .006 * height):
            continue  # detached punctuation in a body paragraph is not a page counter
        side = 'left' if x1 <= .22 * width else 'right'
        candidates.append({'box': tuple(value / size for value, size in
            zip(group.box, (width, height, width, height))), 'kind': kind, 'side': side,
            'near_figure': near_figure,
            'signature': mask.crop(group.box).resize((24, 24), Image.Resampling.NEAREST).tobytes()})
    return candidates


def slide_canvas_box(image):
    """Locate a white slide inside a recorded editor, confirmed by its thumbnail rail."""
    scale = min(1.0, 800 / image.width)
    sample = image.convert('RGB').resize((round(image.width * scale), round(image.height * scale)))
    width, height = sample.size
    red, green, blue = sample.split()
    white = ImageChops.darker(ImageChops.darker(red, green), blue).point(lambda v: 255 if v >= 238 else 0)
    components = connected_components(white)
    for component in sorted(components, key=lambda c: -_area(c.box)):
        x0, y0, x1, y1 = component.box
        w, h = x1 - x0, y1 - y0
        if not (.45 * width <= w <= .9 * width and .4 * height <= h <= .9 * height
                and 1.25 <= w / h <= 2.1 and x0 >= .08 * width and y0 >= .04 * height):
            continue
        thumbnails = [c for c in components if c.box[2] < x0 - .01 * width
                      and .03 * width <= c.width <= .16 * width
                      and .025 * height <= c.height <= .18 * height]
        if len(thumbnails) < 3:
            continue
        # The slide is separated from editor controls by a neutral grey gutter.
        probes = [(max(0, x0 - 4), round(y0 + h * fraction)) for fraction in (.2, .5, .8)]
        probes += [(round(x0 + w * fraction), max(0, y0 - 4)) for fraction in (.2, .5, .8)]
        grey = sum(80 <= min(sample.getpixel(point)) <= 235
                   and max(sample.getpixel(point)) - min(sample.getpixel(point)) <= 30 for point in probes)
        if grey < 4:
            continue
        return (round(x0 / scale) + 1, round(y0 / scale) + 1,
                round(x1 / scale) - 1, round(y1 / scale) - 1)
    return (0, 0, image.width, image.height)


def pdf_footer_boxes(pdf):
    """Confirm page furniture from repeated corner positions or a footer-number/logo pair.

    Analysis uses complete connected components, so a diagram touching a corner
    is not cut at a fixed margin. Lone, unconfirmed corner annotations stay intact.
    Returned boxes are normalized to the page, independently of render resolution.
    """
    pages = []
    for page in pdf:
        thumbnail = _thumbnail(page, width=640)
        canvas = slide_canvas_box(thumbnail)
        candidates = _footer_candidates(thumbnail.crop(canvas))
        for candidate in candidates:
            x0, y0, x1, y1 = candidate['box']
            candidate['page_box'] = ((canvas[0] + x0 * (canvas[2] - canvas[0])) / thumbnail.width,
                                     (canvas[1] + y0 * (canvas[3] - canvas[1])) / thumbnail.height,
                                     (canvas[0] + x1 * (canvas[2] - canvas[0])) / thumbnail.width,
                                     (canvas[1] + y1 * (canvas[3] - canvas[1])) / thumbnail.height)
        pages.append(candidates)
    result = {}
    for number, candidates in enumerate(pages, 1):
        paired = (any(c['side'] == 'left' and c['kind'] == 'text' and not c['near_figure'] for c in candidates)
                  and any(c['side'] == 'right' and c['kind'] == 'graphic' and not c['near_figure'] for c in candidates))
        boxes = []
        for candidate in candidates:
            box = candidate['box']
            def matches(other):
                return (other['kind'] == candidate['kind'] and other['side'] == candidate['side']
                        and max(abs(a - b) for a, b in zip(box, other['box'])) <= .018
                        and (candidate['kind'] == 'text' or sum(a != b for a, b in zip(
                            candidate['signature'], other['signature'])) <= .12 * 24 * 24))
            repeated = sum(any(matches(other) for other in page) for page in pages)
            isolated = any(matches(other) and not other['near_figure'] for page in pages for other in page)
            if (paired and not candidate['near_figure']) or (repeated >= max(2, min(3, len(pages))) and isolated):
                boxes.append(candidate['page_box'])
        result[number] = boxes
    return result


def _contained(earlier, later):
    """True when ``later`` keeps almost every visible pixel of ``earlier``."""
    if earlier.size != later.size:
        return False
    background = background_color(later)
    if background is None:
        return False
    before = foreground_mask(earlier, background, 48)
    after = foreground_mask(later, background, 48)
    before_count = before.histogram()[255]
    after_count = after.histogram()[255]
    if before_count < .004 * earlier.width * earlier.height or after_count < before_count:
        return False
    difference = ImageChops.difference(earlier, later).convert('L').point(lambda value: 255 if value > 48 else 0)
    changed = ImageChops.multiply(difference, before)
    lost = changed.histogram()[255]
    return lost <= .03 * before_count and after_count > before_count * 1.002


def build_groups(pdf):
    """Group pages into progressive-build chains; the final page holds the complete slide."""
    groups, current, previous = [], [], None
    for number, page in enumerate(pdf, 1):
        thumbnail = _thumbnail(page)
        if previous is not None and current and _contained(previous, thumbnail):
            current.append(number)
        else:
            if current:
                groups.append(current)
            current = [number]
        previous = thumbnail
    if current:
        groups.append(current)
    return groups


def page_image(page, *, max_width=2600):
    """Render a page at (about) native raster resolution, or 2x for vector pages."""
    import pymupdf as fitz
    zoom = 2.0
    area = page.rect.get_area()
    for info in page.get_image_info():
        bbox = fitz.Rect(info['bbox'])
        if bbox.get_area() >= .8 * area and bbox.width > 0 and info.get('width'):
            zoom = info['width'] / bbox.width
            break
    zoom = max(1.0, min(zoom, 4.0, max_width / max(1, page.rect.width)))
    pixmap = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
    return Image.frombytes('RGB', (pixmap.width, pixmap.height), pixmap.samples), zoom


def page_figures(page, *, footer_boxes=()):
    """Return [(region, cropped PIL image)] and the full page image for one PDF page.

    Pointer dots are removed from the page image as well: the vision model
    sees it for context and would otherwise describe the dot as a marker.
    """
    image, zoom = page_image(page)
    image, _count = remove_pointer_dots(image)
    canvas = slide_canvas_box(image)
    if canvas != (0, 0, image.width, image.height):
        content = image.crop(canvas)
        image = Image.new('RGB', image.size, background_color(content) or (255, 255, 255))
        image.paste(content, canvas[:2])
    background = background_color(image)
    if background is not None and footer_boxes:
        draw = ImageDraw.Draw(image)
        pad = max(2, round(image.width / 640))
        for box in footer_boxes:
            x0, y0, x1, y1 = (round(value * size) for value, size in
                              zip(box, (image.width, image.height, image.width, image.height)))
            draw.rectangle((x0 - pad, y0 - pad, x1 + pad, y1 + pad), fill=background)
    regions = detect_content_figures(image, canvas)
    return image, zoom, [(region, crop_figure(image, region, background)) for region in regions]


def detect_content_figures(image, canvas=None, *, max_figures=3):
    """Measure thresholds against the slide canvas, retaining PDF-page coordinates."""
    canvas = tuple(canvas or (0, 0, image.width, image.height))
    if canvas == (0, 0, image.width, image.height):
        return detect_figures(image, max_figures=max_figures)
    ox, oy = canvas[:2]
    def moved(box):
        return (box[0] + ox, box[1] + oy, box[2] + ox, box[3] + oy)
    return [FigureRegion(moved(region.box), moved(region.seed_box), [moved(box) for box in region.erase], canvas)
            for region in detect_figures(image.crop(canvas), max_figures=max_figures)]
