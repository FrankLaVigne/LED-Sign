"""Turn a sentence into a picture that fits the sign."""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageColor, ImageDraw, ImageFont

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

LAYOUTS = ("auto", "static", "scroll")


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
        or code in (0x203C, 0x2049, 0x2122, 0x2139, 0x3030, 0x303D)
        or 0x2190 <= code <= 0x21FF
        or 0x2300 <= code <= 0x23FF
    )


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
        if not _is_emoji_base(code):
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


@lru_cache(maxsize=256)
def _emoji_glyph(emoji: str) -> Image.Image | None:
    """One emoji at the font's native size, cropped, or None if unavailable."""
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


def _icon_image(icon: str, height: int) -> Image.Image | None:
    """The emoji as a picture that is at most ``height`` pixels tall."""
    glyph = _emoji_glyph(icon)
    if glyph is None:
        return None
    scale = height / max(glyph.size)
    return glyph.resize(
        (max(1, round(glyph.width * scale)), max(1, round(glyph.height * scale))),
        Image.LANCZOS,
    )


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
    lines: list[str], font_path: str | None, color, width: int, height: int
) -> tuple[int, list[str]] | None:
    """Largest font size at which each given line fits its share of the sign."""
    for size in range(MAX_FONT_SIZE, MIN_FONT_SIZE - 1, -1):
        if _lines_fit(lines, font_path, size, color, width, height):
            return size, lines
    return None


def _fit_lines(
    text: str, font_path: str | None, color, width: int, height: int, line_count: int
) -> tuple[int, list[str]] | None:
    """Largest font size at which the text fits in exactly line_count lines."""
    words = text.split()
    if len(words) < line_count:
        return None
    for size in range(MAX_FONT_SIZE, MIN_FONT_SIZE - 1, -1):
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


def render_text(
    text: str,
    width: int,
    height: int,
    *,
    color: str = "white",
    background: str = "black",
    font_path: str | None = None,
    layout: str = "auto",
) -> Rendered:
    """Draw text for a sign that is width x height pixels.

    Emoji are drawn in colour from the system emoji font when there is one.

    ``auto`` shows the text still, on one or two lines, when it fits, and
    scrolls it otherwise. ``static`` never scrolls and raises
    :class:`TextDoesNotFit` instead. ``scroll`` always scrolls.

    ``{red}`` or ``{#ff8800}`` in the text changes the colour of what follows,
    and ``{}`` changes it back.

    Line breaks in the text are kept when the text is shown still. Scrolling
    text is always a single line.
    """
    if layout not in LAYOUTS:
        raise ValueError(f"layout must be one of {LAYOUTS}")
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
                _fit_given_lines(given, font_path, fill, room, height)
                if len(given) > 1
                else max(
                    (
                        option
                        for count in (1, 2)
                        if (option := _fit_lines(text, font_path, fill, room, height, count))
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
            fit = _fit_given_lines(given, font_path, fill, width, height)
            options = [fit] if fit else []
        else:
            options = [
                fit
                for count in (1, 2)
                if (fit := _fit_lines(text, font_path, fill, width, height, count))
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

    image, size = _draw_scroll(text, font_path, width, height, fill, back)
    return Rendered(image, True, size, (text,))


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
