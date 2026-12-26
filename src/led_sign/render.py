"""Turn a sentence into a picture that fits the sign."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from io import BytesIO

from PIL import Image, ImageColor, ImageDraw, ImageFont, ImageOps

try:  # HarfBuzz joins multi-part emoji (flags, skin tones, families) into one picture.
    import uharfbuzz as hb
except ImportError:  # pragma: no cover - the plain path below still draws simple emoji
    hb = None

# Bold sans-serif fonts read best on a low-resolution sign. The first one
# found is used; Pillow's built-in font is the fallback.
FONT_CANDIDATES = (
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/System/Library/Fonts/Supplemental/Verdana Bold.ttf",
    "/Library/Fonts/Arial Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
)

MIN_FONT_SIZE = 9
MAX_FONT_SIZE = 40
LINE_GAP = 1
SCROLL_PADDING = 8
# The picture's byte length must fit the protocol's fields comfortably.
MAX_SCROLL_WIDTH = 4096

LAYOUTS = ("auto", "static", "scroll", "twoline")


@dataclass(frozen=True)
class Rendered:
    image: Image.Image
    scroll: bool
    font_size: int
    lines: tuple[str, ...]


class TextDoesNotFit(ValueError):
    """The text cannot be shown without scrolling."""


def default_font_path() -> str | None:
    for candidate in FONT_CANDIDATES:
        if Path(candidate).is_file():
            return candidate
    return None


EMOJI_FONT_CANDIDATES = (
    "/System/Library/Fonts/Apple Color Emoji.ttc",
    "/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf",
    "/usr/share/fonts/noto/NotoColorEmoji.ttf",
    "C:/Windows/Fonts/seguiemj.ttf",
)
# Colour emoji fonts are mostly bitmap fonts that only load at fixed sizes.
EMOJI_STRIKE_SIZES = (64, 109, 48, 96, 32)

_ZWJ = 0x200D
_VARIATION_SELECTOR = 0xFE0F
_KEYCAP = 0x20E3


def _is_emoji_base(code: int) -> bool:
    return (
        0x1F000 <= code <= 0x1FAFF
        or 0x2600 <= code <= 0x27BF
        or 0x2B00 <= code <= 0x2BFF
        or code in (0x203C, 0x2049, 0x2122, 0x2139, 0x3030, 0x303D, 0x25FD, 0x25FE)
        or 0x2190 <= code <= 0x21FF
        or 0x2300 <= code <= 0x23FF
    )


def _is_keycap_base(char: str) -> bool:
    return char in "0123456789#*"


def _is_emoji_modifier(code: int) -> bool:
    return (
        code in (_VARIATION_SELECTOR, _KEYCAP)
        or 0x1F3FB <= code <= 0x1F3FF  # skin tones
        or 0xE0020 <= code <= 0xE007F  # tag characters in subdivision flags
    )


def _is_regional_indicator(code: int) -> bool:
    return 0x1F1E6 <= code <= 0x1F1FF


def split_emoji(text: str) -> list[tuple[bool, str]]:
    """Split text into runs: (False, plain text) or (True, one emoji)."""
    runs: list[tuple[bool, str]] = []
    plain = ""
    i = 0
    while i < len(text):
        code = ord(text[i])
        following = text[i + 1 : i + 3]
        if _is_keycap_base(text[i]):
            # "1" is a digit unless a keycap mark follows it.
            is_emoji = following[:1] == chr(_KEYCAP) or following == chr(
                _VARIATION_SELECTOR
            ) + chr(_KEYCAP)
        else:
            # A variation selector asks for the emoji form of any symbol (©️, ▶️).
            is_emoji = _is_emoji_base(code) or (
                code > 0x7F and following[:1] == chr(_VARIATION_SELECTOR)
            )
        if not is_emoji:
            plain += text[i]
            i += 1
            continue
        j = i + 1
        if _is_regional_indicator(code):
            if j < len(text) and _is_regional_indicator(ord(text[j])):
                j += 1  # two regional indicators make one flag
        else:
            while j < len(text):
                nxt = ord(text[j])
                if _is_emoji_modifier(nxt):
                    j += 1
                elif nxt == _ZWJ and j + 1 < len(text) and _is_emoji_base(ord(text[j + 1])):
                    j += 2
                else:
                    break
        if plain:
            runs.append((False, plain))
            plain = ""
        runs.append((True, text[i:j]))
        i = j
    if plain:
        runs.append((False, plain))
    return runs


@lru_cache(maxsize=1)
def _emoji_font() -> ImageFont.FreeTypeFont | None:
    for candidate in EMOJI_FONT_CANDIDATES:
        if not Path(candidate).is_file():
            continue
        for size in EMOJI_STRIKE_SIZES:
            try:
                return ImageFont.truetype(candidate, size)
            except OSError:
                continue
    return None


EMOJI_PPEM = 64


@lru_cache(maxsize=1)
def _emoji_shaper():
    """A HarfBuzz font for the colour-emoji font, or None if that cannot be had."""
    if hb is None:
        return None
    for candidate in EMOJI_FONT_CANDIDATES:
        if not Path(candidate).is_file():
            continue
        try:
            face = hb.Face(hb.Blob.from_file_path(candidate), 0)
            if not face.has_color_png:
                continue
            font = hb.Font(face)
            font.ppem = (EMOJI_PPEM, EMOJI_PPEM)
            return font
        except Exception:  # an unreadable font is the same as no font
            continue
    return None


def _shape_emoji(emoji: str):
    """Shape one emoji. Return (font, glyph infos, positions), or None."""
    font = _emoji_shaper()
    if font is None:
        return None
    buffer = hb.Buffer()
    buffer.add_str(emoji)
    buffer.guess_segment_properties()
    hb.shape(font, buffer)
    infos, positions = buffer.glyph_infos, buffer.glyph_positions
    if not infos or any(info.codepoint == 0 for info in infos):
        return None  # the font lacks part of it
    return font, infos, positions


def emoji_is_drawable(emoji: str) -> bool:
    """True if this machine draws the emoji as one picture, as intended."""
    if _emoji_shaper() is not None:
        shaped = _shape_emoji(emoji)
        if shaped is None:
            return False
        font, _, positions = shaped
        # Parts the font cannot join come out side by side, wider than one cell.
        if sum(position.x_advance for position in positions) > font.face.upem:
            return False
        return _shaped_emoji_glyph(emoji) is not None
    glyph = _emoji_glyph(emoji)
    return glyph is not None and glyph.width <= glyph.height * 1.35


_FACING_RIGHT = ".u27A1"


def _glyph_picture(font, glyph: int) -> Image.Image | None:
    """The colour picture stored for one glyph of the emoji font."""
    try:
        png = font.get_glyph_color_png(glyph)
        return Image.open(BytesIO(png.data)).convert("RGBA")
    except Exception:  # no picture is stored for this glyph
        pass
    # Apple stores "facing right" people as a mirror of the usual glyph.
    try:
        name = font.glyph_to_string(glyph)
        if name.endswith(_FACING_RIGHT):
            usual = font.glyph_from_string(name[: -len(_FACING_RIGHT)])
            png = font.get_glyph_color_png(usual)
            picture = Image.open(BytesIO(png.data)).convert("RGBA")
            return picture.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    except Exception:
        pass
    return None


def _shaped_emoji_glyph(emoji: str) -> Image.Image | None:
    shaped = _shape_emoji(emoji)
    if shaped is None:
        return None
    font, infos, positions = shaped
    per_unit = EMOJI_PPEM / font.face.upem
    pieces: list[tuple[int, int, Image.Image]] = []
    cursor = 0
    for info, position in zip(infos, positions):
        picture = _glyph_picture(font, info.codepoint)
        if picture is not None:
            x = round((cursor + position.x_offset) * per_unit)
            pieces.append((x, round(-position.y_offset * per_unit), picture))
        cursor += position.x_advance
    if not pieces:
        return None
    left = min(x for x, _, _ in pieces)
    top = min(y for _, y, _ in pieces)
    width = max(x + picture.width for x, _, picture in pieces) - left
    height = max(y + picture.height for _, y, picture in pieces) - top
    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    for x, y, picture in pieces:
        canvas.alpha_composite(picture, (x - left, y - top))
    box = canvas.getbbox()
    return canvas.crop(box) if box else None


@lru_cache(maxsize=256)
def _emoji_glyph(emoji: str) -> Image.Image | None:
    """One emoji at the font's native size, cropped, or None if unavailable."""
    if _emoji_shaper() is not None:
        return _shaped_emoji_glyph(emoji)
    font = _emoji_font()
    if font is None:
        return None
    side = font.size * 2
    canvas = Image.new("RGBA", (side * 2, side), (0, 0, 0, 0))
    try:
        ImageDraw.Draw(canvas).text(
            (font.size // 4, font.size // 4), emoji, font=font, embedded_color=True
        )
    except OSError:
        return None
    box = canvas.getbbox()
    return canvas.crop(box) if box else None


# "{icon:X}" at the start of the text draws the emoji X large, at the left.
_ICON = re.compile(r"^\{icon:([^{}]+)\}\s*")
ICON_GAP = 3


def split_icon(text: str) -> tuple[str, str]:
    """Split a leading "{icon:X}" off the text. Return (icon, rest)."""
    match = _ICON.match(text)
    if not match:
        return "", text
    return match.group(1), text[match.end() :]


_ROAD = re.compile(r"(I|US|MD)[- ]?(\d{1,3})", re.IGNORECASE)
_INTERSTATE_RED = (224, 32, 40)
_INTERSTATE_BLUE = (0, 80, 208)
_SHIELD_SCALE = 4  # shields are drawn this much larger, then shrunk, for smooth edges


def road_shield(kind: str, number: str, height: int, font_path: str | None = None) -> Image.Image:
    """A small route marker: Interstate, US route or Maryland state route.

    ``kind`` is "I", "US" or "MD". The Interstate one is the red and blue
    shield; the US one is a white shield; Maryland's is a white square with
    the state's name across the top, which at this size is only a row of
    marks.
    """
    kind = kind.upper()
    width = height + (4 if len(number) >= 3 else 0)
    big = _SHIELD_SCALE
    shape = Image.new("RGBA", (width * big, height * big), (0, 0, 0, 0))
    draw = ImageDraw.Draw(shape)
    w, h = shape.size
    if kind == "MD":
        draw.rounded_rectangle((0, 0, w - 1, h - 1), radius=2 * big, fill=(255, 255, 255, 255))
        text_colour, centre = (0, 0, 0), 0.60
    else:
        # A shield: flat top with rounded shoulders, sides curving in to a point.
        outline = [(0.0, 0.10), (0.16, 0.0), (0.84, 0.0), (1.0, 0.10)]
        for step in range(0, 11):
            t = step / 10
            outline.append((1.0 - 0.5 * t**2.2, 0.10 + 0.90 * t**0.75))
        for step in range(9, -1, -1):
            t = step / 10
            outline.append((0.5 * t**2.2, 0.10 + 0.90 * t**0.75))
        points = [(x * (w - 1), y * (h - 1)) for x, y in outline]
        if kind == "I":
            draw.polygon(points, fill=(*_INTERSTATE_BLUE, 255))
            band = Image.new("RGBA", shape.size, (0, 0, 0, 0))
            ImageDraw.Draw(band).rectangle((0, 0, w, int(h * 0.27)), fill=(*_INTERSTATE_RED, 255))
            shape.paste(band, (0, 0), Image.composite(band, Image.new("RGBA", shape.size), shape))
            text_colour, centre = (255, 255, 255), 0.58
        else:
            draw.polygon(points, fill=(255, 255, 255, 255))
            text_colour, centre = (0, 0, 0), 0.45
    image = shape.resize((width, height), Image.LANCZOS)
    draw = ImageDraw.Draw(image)
    if kind == "MD":
        for x in range(3, width - 3, 2):  # stands in for the word MARYLAND
            draw.point((x, 3), fill=(0, 0, 0, 255))
    font_path = font_path or default_font_path()
    for size in range(max(MIN_FONT_SIZE, height // 2 + 1), 6, -1):
        font = _load_font(font_path, size)
        left, top, right, bottom = draw.textbbox((0, 0), number, font=font)
        if right - left <= width - 4:
            break
    x = (width - (right - left)) // 2 - left
    y = round(height * centre - (bottom - top) / 2) - top
    draw.text((x, y), number, font=font, fill=(*text_colour, 255))
    return image


def _icon_image(icon: str, height: int) -> Image.Image | None:
    """The icon as a picture at most ``height`` pixels tall.

    An emoji, or the name of a road such as "I-270", "US 40" or "MD 27",
    which is drawn as its route marker.
    """
    road = _ROAD.fullmatch(icon.strip())
    if road:
        return road_shield(road.group(1), road.group(2), height)
    glyph = _emoji_glyph(icon)
    if glyph is None:
        return None
    scale = height / max(glyph.size)
    return glyph.resize(
        (max(1, round(glyph.width * scale)), max(1, round(glyph.height * scale))),
        Image.LANCZOS,
    )


# "{col}" splits a still picture into equal columns, each laid out by itself.
COLUMN = "{col}"
MAX_COLUMNS = 4


COLUMN_GAP = 4


def _render_columns(
    parts: list[str], width: int, height: int, color: str, background: str, font_path
) -> Rendered:
    """Draw each part in its own column. Raises TextDoesNotFit if one is too long.

    Every column uses the same letter size, the largest that fits them all.
    """
    each = width // len(parts)
    inner = each - COLUMN_GAP

    def draw(part: str, largest: int) -> Rendered:
        return render_text(
            part, inner, height, color=color, background=background,
            font_path=font_path, layout="static", max_font_size=largest,
        )

    size = min(draw(part, MAX_FONT_SIZE).font_size for part in parts)
    image = Image.new("RGB", (width, height), ImageColor.getrgb(background)[:3])
    left = (width - each * len(parts)) // 2 + COLUMN_GAP // 2
    lines: list[str] = []
    for index, part in enumerate(parts):
        column = draw(part, size)
        image.paste(column.image, (left + index * each, 0))
        lines.extend(column.lines)
    return Rendered(image, False, size, tuple(lines))


# "{red}" or "{#ff8800}" switches the text colour; "{}" switches it back.
_MARKER = re.compile(r"\{([^{}\s]*)\}")


def _marker_colour(name: str) -> tuple[int, int, int] | None:
    try:
        return ImageColor.getrgb(name)[:3]
    except ValueError:
        return None


def split_colours(
    line: str, default: tuple[int, int, int]
) -> list[tuple[tuple[int, int, int], str]]:
    """Split a line at its colour markers into (colour, text) spans.

    Braces that do not name a colour are kept as ordinary text.
    """
    spans: list[tuple[tuple[int, int, int], str]] = []
    colour = default
    text = ""
    last = 0
    for match in _MARKER.finditer(line):
        name = match.group(1)
        new = default if name == "" else _marker_colour(name)
        if new is None:
            continue
        text += line[last : match.start()]
        last = match.end()
        if text:
            spans.append((colour, text))
            text = ""
        colour = new
    text += line[last:]
    if text:
        spans.append((colour, text))
    return spans


def strip_colours(line: str) -> str:
    """Remove colour markers, keeping the text."""
    return "".join(text for _, text in split_colours(line, (0, 0, 0)))


def _carry_colours(lines: list[str]) -> list[str]:
    """Make a colour that is still active at a line's end start the next line."""
    carried: list[str] = []
    active = ""
    for line in lines:
        carried.append(active + line if active else line)
        for match in _MARKER.finditer(line):
            name = match.group(1)
            if name == "":
                active = ""
            elif _marker_colour(name) is not None:
                active = match.group(0)
    return carried


@lru_cache(maxsize=64)
def _load_font(font_path: str | None, size: int) -> ImageFont.ImageFont:
    if font_path:
        return ImageFont.truetype(font_path, size)
    return ImageFont.load_default(size)


@lru_cache(maxsize=2048)
def _line_image(
    line: str, font_path: str | None, size: int, color: tuple[int, int, int]
) -> Image.Image:
    """Draw one line on a transparent background, cropped to what is drawn.

    The result is cached and shared, so callers must not modify it.
    """
    font = _load_font(font_path, size)
    baseline = size * 2
    emoji_side = max(8, round(size * 0.95))
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    probe.fontmode = "1"  # no anti-aliasing: every LED is fully on or off

    # Each entry is (x, emoji picture or None, text, text colour).
    placed: list[tuple[int, Image.Image | None, str, tuple[int, int, int]]] = []
    x = 2
    for colour, span in split_colours(line, color):
        for is_emoji, run in split_emoji(span):
            glyph = _emoji_glyph(run) if is_emoji else None
            if glyph is not None:
                scale = emoji_side / max(glyph.size)
                small = glyph.resize(
                    (
                        max(1, round(glyph.width * scale)),
                        max(1, round(glyph.height * scale)),
                    ),
                    Image.LANCZOS,
                )
                placed.append((x + 1, small, run, colour))
                x += small.width + 2
            else:
                placed.append((x, None, run, colour))
                x += round(probe.textlength(run, font=font))

    canvas = Image.new("RGBA", (x + 4, size * 3), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)
    draw.fontmode = "1"
    for at, picture, run, colour in placed:
        if picture is not None:
            # Sit the emoji slightly below the baseline, like a letter with a tail.
            top = baseline + round(emoji_side * 0.12) - picture.height
            canvas.alpha_composite(picture, (at, top))
        else:
            draw.text((at, baseline), run, font=font, fill=(*colour, 255), anchor="ls")
    box = canvas.getbbox()
    if box is None:
        return Image.new("RGBA", (1, 1), (0, 0, 0, 0))
    return canvas.crop(box)


def _wrap(
    words: list[str], font_path, size: int, color, width: int, max_lines: int
) -> list[str] | None:
    """Greedy word wrap. Return None if it needs more than max_lines."""
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}" if current else word
        if _line_image(candidate, font_path, size, color).width <= width:
            current = candidate
            continue
        if not current:
            return None  # a single word is wider than the sign
        lines.append(current)
        if len(lines) >= max_lines:
            return None
        current = word
        if _line_image(current, font_path, size, color).width > width:
            return None
    if current:
        lines.append(current)
    return _carry_colours(lines)


def _band(height: int, line_count: int) -> int:
    """Rows available to each line."""
    return (height - LINE_GAP * (line_count - 1)) // line_count


def _lines_fit(lines: list[str], font_path, size: int, color, width: int, height: int) -> bool:
    band = _band(height, len(lines))
    images = [_line_image(line, font_path, size, color) for line in lines]
    return all(image.width <= width and image.height <= band for image in images)


def _fit_given_lines(
    lines: list[str], font_path: str | None, color, width: int, height: int,
    largest: int = MAX_FONT_SIZE,
) -> tuple[int, list[str]] | None:
    """Largest font size at which each given line fits its share of the sign."""
    for size in range(largest, MIN_FONT_SIZE - 1, -1):
        if _lines_fit(lines, font_path, size, color, width, height):
            return size, lines
    return None


def _fit_lines(
    text: str, font_path: str | None, color, width: int, height: int, line_count: int,
    largest: int = MAX_FONT_SIZE,
) -> tuple[int, list[str]] | None:
    """Largest font size at which the text fits in exactly line_count lines."""
    words = text.split()
    if len(words) < line_count:
        return None
    for size in range(largest, MIN_FONT_SIZE - 1, -1):
        lines = _wrap(words, font_path, size, color, width, line_count)
        if lines is None or len(lines) != line_count:
            continue
        if _lines_fit(lines, font_path, size, color, width, height):
            return size, lines
    return None


def _draw_static(
    lines: list[str], font_path, size: int, width: int, height: int, color, background
) -> Image.Image:
    image = Image.new("RGBA", (width, height), (*background, 255))
    band = _band(height, len(lines))
    used = band * len(lines) + LINE_GAP * (len(lines) - 1)
    y0 = (height - used) // 2
    for index, line in enumerate(lines):
        strip = _line_image(line, font_path, size, color)
        x = (width - strip.width) // 2
        y = y0 + index * (band + LINE_GAP) + (band - strip.height) // 2
        image.alpha_composite(strip, (x, y))
    return image.convert("RGB")


def _draw_scroll(
    text: str, font_path: str | None, width: int, height: int, color, background
) -> tuple[Image.Image, int]:
    for size in range(MAX_FONT_SIZE, MIN_FONT_SIZE - 1, -1):
        strip = _line_image(text, font_path, size, color)
        if strip.height <= height - 2:
            break
    else:
        # Even the smallest size is too tall; trim it rather than fail.
        strip = strip.crop((0, 0, strip.width, height))
    total = max(width, strip.width + 2 * SCROLL_PADDING)
    if total > MAX_SCROLL_WIDTH:
        raise TextDoesNotFit(
            f"The text is too long to send: it is {total} pixels wide and the "
            f"limit is {MAX_SCROLL_WIDTH}."
        )
    image = Image.new("RGBA", (total, height), (*background, 255))
    image.alpha_composite(strip, (SCROLL_PADDING, (height - strip.height) // 2))
    return image.convert("RGB"), size


def split_screens(
    text: str, width: int, height: int, font_path: str | None = None
) -> list[str]:
    """Break long text into still screens of two lines each.

    The letters are as large as two lines allow. Returns the text of each
    screen, with a line break between its lines; text with a word too wide
    for the sign comes back whole.
    """
    text = " ".join(text.split())
    words = text.split()
    if not words:
        return [text]
    if font_path is None:
        font_path = default_font_path()
    white = (255, 255, 255)
    band = _band(height, 2)
    for size in range(MAX_FONT_SIZE, MIN_FONT_SIZE - 1, -1):
        if _line_image(text, font_path, size, white).height <= band:
            break
    lines = _wrap(words, font_path, size, white, width, len(words))
    if lines is None:
        return [text]
    return ["\n".join(lines[index : index + 2]) for index in range(0, len(lines), 2)]


def _split_in_two(text: str) -> list[str]:
    """Break the text at the space that makes its two lines closest in length."""
    words = text.split()
    if len(words) < 2:
        return [text]
    lengths = [len(strip_colours(word)) for word in words]
    total = sum(lengths) + len(words) - 1
    best, best_longest, first = 1, total, -1
    for index in range(1, len(words)):
        first += lengths[index - 1] + 1  # the first line's length with this many words
        longest = max(first, total - first - 1)
        if longest < best_longest:
            best, best_longest = index, longest
    return _carry_colours([" ".join(words[:best]), " ".join(words[best:])])


def _draw_scroll_two_lines(
    lines: list[str], font_path: str | None, width: int, height: int, color, background
) -> tuple[Image.Image, int]:
    """A wide picture with two lines, one above the other, that scroll together."""
    band = _band(height, len(lines))
    for size in range(MAX_FONT_SIZE, MIN_FONT_SIZE - 1, -1):
        strips = [_line_image(line, font_path, size, color) for line in lines]
        if all(strip.height <= band for strip in strips):
            break
    else:
        strips = [strip.crop((0, 0, strip.width, min(strip.height, band))) for strip in strips]
    total = max(width, max(strip.width for strip in strips) + 2 * SCROLL_PADDING)
    if total > MAX_SCROLL_WIDTH:
        raise TextDoesNotFit(
            f"The text is too long to send: it is {total} pixels wide and the "
            f"limit is {MAX_SCROLL_WIDTH}."
        )
    image = Image.new("RGBA", (total, height), (*background, 255))
    used = band * len(lines) + LINE_GAP * (len(lines) - 1)
    y0 = (height - used) // 2
    for index, strip in enumerate(strips):
        y = y0 + index * (band + LINE_GAP) + (band - strip.height) // 2
        image.alpha_composite(strip, (SCROLL_PADDING, y))
    return image.convert("RGB"), size


def render_text(
    text: str,
    width: int,
    height: int,
    *,
    color: str = "white",
    background: str = "black",
    font_path: str | None = None,
    layout: str = "auto",
    max_font_size: int = MAX_FONT_SIZE,
) -> Rendered:
    """Draw text for a sign that is width x height pixels.

    Emoji are drawn in colour from the system emoji font when there is one.

    ``auto`` shows the text still, on one or two lines, when it fits, and
    scrolls it otherwise. ``static`` never scrolls and raises
    :class:`TextDoesNotFit` instead. ``scroll`` always scrolls.

    ``{red}`` or ``{#ff8800}`` in the text changes the colour of what follows,
    and ``{}`` changes it back. ``{col}`` starts a new column when the text is
    shown still.

    Line breaks in the text are kept when the text is shown still. Scrolling
    text is a single line, except with the ``twoline`` layout: that one is
    like ``auto``, but text that has to scroll is split over two lines of
    smaller letters, which scroll together and get past in less time.
    """
    if layout not in LAYOUTS:
        raise ValueError(f"layout must be one of {LAYOUTS}")
    if COLUMN in text:
        parts = [part for part in text.split(COLUMN) if part.strip()]
        if 1 < len(parts) <= MAX_COLUMNS and layout != "scroll":
            try:
                return _render_columns(parts, width, height, color, background, font_path)
            except TextDoesNotFit:
                if layout == "static":
                    raise
        # One column, too many, no room, or scrolling: run them together.
        text = "   ".join(" ".join(part.split()) for part in parts)
    icon, text = split_icon(text.lstrip())
    given = [" ".join(line.split()) for line in text.splitlines()]
    given = [line for line in given if line]
    text = " ".join(given)
    if not strip_colours(text).strip() and not icon:
        raise ValueError("There is no text to show.")
    given = _carry_colours(given)
    fill = ImageColor.getrgb(color)[:3]
    back = ImageColor.getrgb(background)[:3]
    if font_path is None:
        font_path = default_font_path()

    if icon:
        picture = _icon_image(icon, height - 2)
        if picture is not None and layout != "scroll":
            # The icon takes the left edge; the text gets what is left.
            room = width - picture.width - ICON_GAP - 1
            fit = (
                _fit_given_lines(given, font_path, fill, room, height, max_font_size)
                if len(given) > 1
                else max(
                    (
                        option
                        for count in (1, 2)
                        if (option := _fit_lines(text, font_path, fill, room, height, count, max_font_size))
                    ),
                    key=lambda option: (option[0], -len(option[1])),
                    default=None,
                )
            ) if given else (MIN_FONT_SIZE, [])
            if fit:
                size, lines = fit
                image = Image.new("RGBA", (width, height), (*back, 255))
                image.alpha_composite(picture, (1, (height - picture.height) // 2))
                if lines:
                    words = _draw_static(lines, font_path, size, room, height, fill, back)
                    image.paste(words, (picture.width + ICON_GAP + 1, 0))
                return Rendered(image.convert("RGB"), False, size, tuple(lines))
        # No room, no emoji font, or scrolling: put the icon in line instead.
        text = f"{icon} {text}".strip()
        given = [f"{icon} {given[0]}", *given[1:]] if given else [icon]
    if layout != "scroll":
        if len(given) > 1:
            fit = _fit_given_lines(given, font_path, fill, width, height, max_font_size)
            options = [fit] if fit else []
        else:
            options = [
                fit
                for count in (1, 2)
                if (fit := _fit_lines(text, font_path, fill, width, height, count, max_font_size))
            ]
        if options:
            # Bigger letters win; one line wins a tie.
            size, lines = max(options, key=lambda fit: (fit[0], -len(fit[1])))
            image = _draw_static(lines, font_path, size, width, height, fill, back)
            return Rendered(image, False, size, tuple(lines))
        if layout == "static":
            raise TextDoesNotFit(
                "The text is too long to show without scrolling on a "
                f"{width}x{height} sign."
            )

    if layout == "twoline":
        lines = given if len(given) == 2 else _split_in_two(text)
        if len(lines) == 2:
            image, size = _draw_scroll_two_lines(lines, font_path, width, height, fill, back)
            return Rendered(image, True, size, tuple(lines))
    image, size = _draw_scroll(text, font_path, width, height, fill, back)
    return Rendered(image, True, size, (text,))


IMAGE_FITS = ("fit", "fill", "stretch", "scroll")
MAX_IMAGE_BYTES = 12_000_000
MAX_IMAGE_PIXELS = 50_000_000


def _blend(low: tuple[int, int, int], high: tuple[int, int, int], share: float) -> tuple[int, int, int]:
    return tuple(round(a + (b - a) * share) for a, b in zip(low, high))


def temperature_graph(
    hours: Sequence[float],
    now: int,
    width: int,
    height: int,
    *,
    cool: str = "#55aaff",
    warm: str = "#ff8800",
    font_path: str | None = None,
) -> Image.Image:
    """Draw a day's temperatures as a line from midnight to midnight.

    The high and the low are written at the left. The line runs from the
    cool colour at the day's low to the warm one at its high, bright up to
    the hour ``now`` (marked with a white dot) and dimmer after it, over a
    faint fill. Ticks along the bottom mark 6 am, noon and 6 pm.
    """
    if len(hours) < 2:
        raise ValueError("A graph needs at least two temperatures.")
    high, low = max(hours), min(hours)
    labels = render_text(
        f"{{{warm}}}{round(high)}\u00b0{{}}\n{{{cool}}}{round(low)}\u00b0{{}}",
        min(26, width // 3), height, font_path=font_path, layout="static",
    ).image
    box = labels.getbbox() or (0, 0, 1, 1)
    labels = labels.crop((box[0], 0, box[2], height))
    image = Image.new("RGB", (width, height), "black")
    image.paste(labels, (0, 0))
    left = labels.width + 3
    span = width - left
    if span < 12:
        raise ValueError("The sign is too narrow for a temperature graph.")
    top, bottom = 1, height - 4
    cool_rgb, warm_rgb = ImageColor.getrgb(cool)[:3], ImageColor.getrgb(warm)[:3]
    last = len(hours) - 1
    pixels = image.load()

    def at(x: int) -> tuple[float, float]:
        """The hour and the temperature at column ``x`` of the graph."""
        hour = x * last / (span - 1)
        index = min(int(hour), last - 1)
        return hour, hours[index] + (hours[index + 1] - hours[index]) * (hour - index)

    def row(value: float) -> int:
        share = (value - low) / (high - low) if high > low else 0.5
        return round(bottom - share * (bottom - top))

    before = None
    for x in range(span):
        hour, value = at(x)
        y = row(value)
        share = (value - low) / (high - low) if high > low else 0.5
        colour = _blend(cool_rgb, warm_rgb, share)
        if hour > now + 0.5:
            colour = tuple(part * 5 // 9 for part in colour)
        for below in range(y + 1, bottom + 1):
            pixels[left + x, below] = tuple(part // 6 for part in colour)
        first, final = (y, y) if before is None else (min(before, y), max(before, y))
        for line in range(first, final + 1):
            if before is None or line != before or line == y:
                pixels[left + x, line] = colour
        before = y
    for mark, tall in ((6, 1), (12, 2), (18, 1)):
        if mark <= last:
            x = left + round(mark * (span - 1) / last)
            for line in range(height - tall, height):
                pixels[x, line] = (110, 110, 110)
    here = left + round(min(now, last) * (span - 1) / last)
    centre = row(hours[min(now, last)])
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            if abs(dx) + abs(dy) < 2 and left <= here + dx < width and 0 <= centre + dy < height:
                pixels[here + dx, centre + dy] = (255, 255, 255)
    return image


def open_image(data: bytes) -> Image.Image:
    """Decode an uploaded picture (PNG, JPEG, GIF, WebP, BMP). Raises ValueError."""
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError("The image file is too large.")
    try:
        image = Image.open(BytesIO(data))
        if image.width * image.height > MAX_IMAGE_PIXELS:
            raise ValueError("The image has too many pixels.")
        image.seek(0)  # an animation is shown as its first frame
        image = ImageOps.exif_transpose(image)  # turn phone photos the right way up
        return image.convert("RGBA")
    except ValueError:
        raise
    except (OSError, SyntaxError, EOFError, Image.DecompressionBombError) as err:
        raise ValueError("That file is not an image this app can read.") from err


def render_image(
    source: Image.Image, width: int, height: int, fit: str = "fit", background: str = "black"
) -> Rendered:
    """Scale a picture for the sign.

    ``fit`` shows all of it with bars at the sides, ``fill`` covers the sign
    and crops what sticks out, ``stretch`` squeezes it to the sign's shape,
    and ``scroll`` makes it as tall as the sign and scrolls it if it is then
    wider than the sign.
    """
    if fit not in IMAGE_FITS:
        raise ValueError(f"fit must be one of {', '.join(IMAGE_FITS)}.")
    back = ImageColor.getrgb(background)[:3]
    source = source.convert("RGBA")
    if source.width < 1 or source.height < 1:
        raise ValueError("The image is empty.")

    def scaled(new_width: int, new_height: int) -> Image.Image:
        size = (max(1, new_width), max(1, new_height))
        # Enlarged pixel art keeps hard edges; photos made smaller are smoothed.
        growing = size[0] >= source.width and size[1] >= source.height
        return source.resize(size, Image.NEAREST if growing else Image.LANCZOS)

    if fit == "stretch":
        picture, canvas_width = scaled(width, height), width
    elif fit == "scroll":
        picture = scaled(round(source.width * height / source.height), height)
        if picture.width > MAX_SCROLL_WIDTH:
            raise ValueError(
                "The image is too wide to scroll: scaled to the sign's height it is "
                f"{picture.width} pixels wide and the limit is {MAX_SCROLL_WIDTH}."
            )
        canvas_width = max(width, picture.width)
    else:
        pick = max if fit == "fill" else min
        ratio = pick(width / source.width, height / source.height)
        picture, canvas_width = scaled(round(source.width * ratio), round(source.height * ratio)), width
    canvas = Image.new("RGBA", (canvas_width, height), (*back, 255))
    canvas.alpha_composite(
        picture.crop(
            (
                max(0, (picture.width - canvas_width) // 2),
                max(0, (picture.height - height) // 2),
                max(0, (picture.width - canvas_width) // 2) + min(picture.width, canvas_width),
                max(0, (picture.height - height) // 2) + min(picture.height, height),
            )
        ),
        (max(0, (canvas_width - picture.width) // 2), max(0, (height - picture.height) // 2)),
    )
    return Rendered(canvas.convert("RGB"), canvas_width > width, 0, ())


def _to_4bit(value: int) -> int:
    """Map an 8-bit colour channel to the sign's 16 brightness levels."""
    if value >= 238:
        return 15
    if value <= 47:
        return 0
    return (value - 47) // 14 + 1


def to_rgb444(image: Image.Image) -> bytes:
    """Encode an image as the sign's pixel format.

    Pixels go column by column, top to bottom, two bytes each:
    ``[red, (green << 4) | blue]`` with four bits per channel.
    """
    rgb = image.convert("RGB")
    pixels = rgb.load()
    out = bytearray()
    for x in range(rgb.width):
        for y in range(rgb.height):
            r, g, b = pixels[x, y]
            out.append(_to_4bit(r))
            out.append((_to_4bit(g) << 4) | _to_4bit(b))
    return bytes(out)


def save_preview(image: Image.Image, path: str, scale: int = 6) -> None:
    """Save an enlarged copy of the picture, one block per LED."""
    big = image.resize((image.width * scale, image.height * scale), Image.NEAREST)
    big.save(path)
