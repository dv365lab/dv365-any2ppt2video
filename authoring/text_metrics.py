"""Measure slide text with the fonts the deck actually uses.

PPT Master sizes text frames from glyph advances measured with FreeType
(``font_advances.json``: advance / font size, no kerning). Its bundled table
covers ten Latin families only, so a template set in Microsoft YaHei falls back
to character-class guesses that under-size capitals such as ``DONE`` by ~20%.
This module applies the same method to the fonts installed on this machine:
families are matched by every localized name in each font's ``name`` table
(``微软雅黑`` and ``Microsoft YaHei`` are one face). When a face is not
installed, the vendored PPT Master table and then the historical estimate are
used, so measurement never blocks rendering.
"""
from __future__ import annotations

from functools import lru_cache
import json
import os
from pathlib import Path
import struct
import sys
import unicodedata
import weakref

A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
_FONT_SUFFIXES = {".ttf", ".ttc", ".otf", ".otc"}
_ADVANCES = Path(__file__).resolve().parents[1] / "skills/ppt-master/scripts/svg_to_pptx/drawingml/font_advances.json"
# PPT Master's synthetic-bold allowance for faces without a bold file.
_SYNTHETIC_BOLD = 1.05


def _font_dirs():
    home = Path.home()
    if sys.platform == "win32":
        return [Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts",
                Path(os.environ.get("LOCALAPPDATA", home / "AppData/Local")) / "Microsoft/Windows/Fonts"]
    if sys.platform == "darwin":
        return [Path("/System/Library/Fonts"), Path("/Library/Fonts"), home / "Library/Fonts"]
    return [Path("/usr/share/fonts"), Path("/usr/local/share/fonts"), home / ".fonts", home / ".local/share/fonts"]


def _faces(path):
    """Yield (index, family names, weight, bold, italic) for each face in a font file."""
    with open(path, "rb") as handle:
        header = handle.read(12)
        if header[:4] == b"ttcf":
            count = struct.unpack(">I", header[8:12])[0]
            offsets = struct.unpack(f">{count}I", handle.read(4 * count))
        else:
            offsets = (0,)
        for index, offset in enumerate(offsets):
            tables = {}
            handle.seek(offset + 4)
            table_count = struct.unpack(">H", handle.read(2))[0]
            handle.seek(offset + 12)
            directory = handle.read(16 * table_count)
            for position in range(table_count):
                tag, _, start, length = struct.unpack(">4sIII", directory[position * 16:position * 16 + 16])
                tables[tag] = (start, length)
            if b"name" not in tables:
                continue
            start, length = tables[b"name"]
            handle.seek(start)
            data = handle.read(length)
            _, records, strings = struct.unpack(">HHH", data[:6])
            names = set()
            for record in range(records):
                platform, encoding, _, name_id, size, at = struct.unpack(">HHHHHH", data[6 + record * 12:18 + record * 12])
                if name_id not in (1, 16):
                    continue
                raw = data[strings + at:strings + at + size]
                try:
                    text = raw.decode("utf-16-be") if platform in (0, 3) else (raw.decode("mac_roman") if encoding == 0 else "")
                except UnicodeDecodeError:
                    continue
                if text.strip():
                    names.add(text.strip().casefold())
            weight, bold, italic = 400, False, False
            if b"OS/2" in tables:
                handle.seek(tables[b"OS/2"][0])
                os2 = handle.read(64)
                if len(os2) >= 64:
                    weight = struct.unpack(">H", os2[4:6])[0]
                    selection = struct.unpack(">H", os2[62:64])[0]
                    bold, italic = bool(selection & 0x20) or weight >= 700, bool(selection & 0x01)
            yield index, names, weight, bold, italic


@lru_cache(maxsize=1)
def installed_fonts():
    """Map each casefolded family name to its faces: (weight, bold, italic, path, index)."""
    registry = {}
    for directory in _font_dirs():
        if not directory.is_dir():
            continue
        for path in directory.rglob("*"):
            if path.suffix.lower() not in _FONT_SUFFIXES or not path.is_file():
                continue
            try:
                for index, names, weight, bold, italic in _faces(path):
                    for name in names:
                        registry.setdefault(name, []).append((weight, bold, italic, str(path), index))
            except (OSError, struct.error, ValueError):
                continue
    return registry


def font_installed(family):
    return bool(family) and family.strip().casefold() in installed_fonts()


@lru_cache(maxsize=64)
def _face(family, bold):
    """Closest installed face as (PIL font, synthetic bold) or None."""
    faces = installed_fonts().get((family or "").strip().casefold())
    if not faces:
        return None
    upright = [face for face in faces if not face[2]] or faces
    exact = [face for face in upright if face[1] == bold]
    chosen = min(exact or upright, key=lambda face: abs(face[0] - (700 if bold else 400)))
    try:
        from PIL import ImageFont
        font = ImageFont.truetype(chosen[3], 1000, index=chosen[4])
    except (OSError, ImportError, ValueError):
        return None
    return font, bold and not chosen[1]


@lru_cache(maxsize=1)
def _bundled_advances():
    try:
        return json.loads(_ADVANCES.read_text(encoding="utf-8"))["families"]
    except (OSError, ValueError, KeyError):
        return {}


def _east_asian(char):
    return unicodedata.east_asian_width(char) in "WF"


class TextMeasure:
    """Callable returning a string's advance width in em (multiply by font size)."""

    def __init__(self, latin=None, east_asian=None, bold=False):
        self.latin, self.east_asian, self.bold = latin, east_asian or latin, bool(bold)
        self._cache = {}
        style = "bold" if self.bold else "regular"
        self._table = (_bundled_advances().get((latin or "").strip().casefold(), {}).get(style) or {}).get("advances")

    @property
    def measured(self):
        """Whether Latin text is measured from an installed font file."""
        return _face(self.latin, self.bold) is not None

    def _char(self, char):
        width = self._cache.get(char)
        if width is not None:
            return width
        if _east_asian(char):
            # Full-width CJK advances one em in CJK faces, and PowerPoint
            # substitutes such a face when the declared one lacks the glyph.
            width = 1.0
        elif (face := _face(self.latin, self.bold)) is not None:
            font, synthetic = face
            width = font.getlength(char) / 1000 * (_SYNTHETIC_BOLD if synthetic else 1)
        elif self._table and char in self._table:
            width = self._table[char]
        else:
            width = 0.56
        self._cache[char] = width
        return width

    def __call__(self, text):
        return sum(self._char(char) for char in str(text))


def _typeface(element, tag):
    node = element.find(A + tag) if element is not None else None
    value = node.get("typeface") if node is not None else None
    return value or None


_THEMES = weakref.WeakKeyDictionary()


def _theme_fonts(slide):
    """(major, minor) as {'latin': ..., 'ea': ..., 'Hans': ...} from the slide's theme."""
    from lxml import etree
    master = slide.slide_layout.slide_master
    cached = _THEMES.get(master.part)
    if cached is not None:
        return cached
    result = ({}, {})
    for relationship in master.part.rels.values():
        if relationship.reltype.endswith("/theme"):
            root = etree.fromstring(relationship.target_part.blob)
            scheme = root.find(f".//{A}fontScheme")
            result = []
            for kind in ("majorFont", "minorFont"):
                fonts = {}
                node = scheme.find(A + kind) if scheme is not None else None
                if node is not None:
                    for tag in ("latin", "ea"):
                        fonts[tag] = _typeface(node, tag)
                    for script in node.findall(A + "font"):
                        fonts[script.get("script")] = script.get("typeface") or None
                result.append(fonts)
            result = tuple(result)
            break
    _THEMES[master.part] = result
    return result


def _style_chain(shape, run_properties=None):
    """rPr-like elements from the most to the least specific."""
    chain = [run_properties] if run_properties is not None else []
    def level_one(element):
        if element is None:
            return None
        style = element.find(f"{P}txBody/{A}lstStyle/{A}lvl1pPr/{A}defRPr")
        return style if style is not None else element.find(f"{A}lstStyle/{A}lvl1pPr/{A}defRPr")
    chain.append(level_one(shape._element))
    title = False
    if getattr(shape, "is_placeholder", False):
        from pptx.enum.shapes import PP_PLACEHOLDER
        title = shape.placeholder_format.type in {PP_PLACEHOLDER.TITLE, PP_PLACEHOLDER.CENTER_TITLE}
        base = getattr(shape, "_base_placeholder", None)
        while base is not None:
            chain.append(level_one(base._element))
            base = getattr(base, "_base_placeholder", None)
    master = shape.part.slide_layout.slide_master if hasattr(shape.part, "slide_layout") else None
    if master is not None:
        styles = master._element.find(f"{P}txStyles")
        if styles is not None:
            name = "titleStyle" if title else ("bodyStyle" if getattr(shape, "is_placeholder", False) else "otherStyle")
            chain.append(styles.find(f"{P}{name}/{A}lvl1pPr/{A}defRPr"))
    return [element for element in chain if element is not None], title


def shape_measure(shape, run_properties=None, language="Hans"):
    """TextMeasure for a shape's first-run style, resolving theme font references."""
    chain, title = _style_chain(shape, run_properties)
    latin = next((_typeface(element, "latin") for element in chain if _typeface(element, "latin")), None)
    east = next((_typeface(element, "ea") for element in chain if _typeface(element, "ea")), None)
    bold = next((element.get("b") in ("1", "true") for element in chain if element.get("b") is not None), False)
    try:
        major, minor = _theme_fonts(shape.part.slide)
    except (AttributeError, KeyError, ValueError):
        major, minor = {}, {}
    def resolve(value, kind):
        if value is None:
            value = "+mj-" + ("lt" if kind == "latin" else "ea") if title else "+mn-" + ("lt" if kind == "latin" else "ea")
        if not value.startswith("+"):
            return value
        fonts = major if value.startswith("+mj") else minor
        return (fonts.get(kind) or fonts.get(language)) if kind == "ea" else fonts.get("latin")
    return TextMeasure(resolve(latin, "latin"), resolve(east, "ea"), bold)


def _text_shapes(shapes):
    for shape in shapes:
        if shape.shape_type == 6:
            yield from _text_shapes(shape.shapes)
        elif getattr(shape, "has_text_frame", False) and shape.text_frame.text.strip():
            yield shape


def missing_fonts(deck, language="Hans"):
    """Fonts that carry visible slide text but are not installed on this machine."""
    missing = {}
    for number, slide in enumerate(deck.slides, 1):
        for shape in _text_shapes(slide.shapes):
            for paragraph in shape.text_frame.paragraphs:
                for run in paragraph.runs:
                    if not run.text.strip():
                        continue
                    measure = shape_measure(shape, run._r.find(A + "rPr"), language)
                    needed = []
                    if any(_east_asian(char) for char in run.text):
                        needed.append(measure.east_asian)
                    if any(not _east_asian(char) and not char.isspace() for char in run.text):
                        needed.append(measure.latin)
                    for family in needed:
                        if family and not font_installed(family):
                            missing.setdefault(family, set()).add(number)
    return {family: sorted(pages) for family, pages in sorted(missing.items())}
