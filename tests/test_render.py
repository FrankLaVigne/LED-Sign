from datetime import datetime

import pytest
from PIL import Image

from led_sign import render
from led_sign.cli import clock_text

W, H = 144, 24


def test_short_text_is_one_static_line():
    rendered = render.render_text("Hi", W, H)
    assert rendered.image.size == (W, H)
    assert not rendered.scroll
    assert rendered.lines == ("Hi",)


def test_text_is_actually_drawn_in_the_colour():
    rendered = render.render_text("Hi", W, H, color="#ff0000")
    colours = {colour for _, colour in rendered.image.getcolors()}
    assert colours == {(0, 0, 0), (255, 0, 0)}


def test_long_text_scrolls_in_auto_and_fails_in_static():
    text = "word " * 20
    rendered = render.render_text(text, W, H)
    assert rendered.scroll
    assert rendered.image.height == H
    assert rendered.image.width > W
    with pytest.raises(render.TextDoesNotFit):
        render.render_text(text, W, H, layout="static")


def test_forced_scroll_is_at_least_sign_width():
    rendered = render.render_text("Hi", W, H, layout="scroll")
    assert rendered.scroll
    assert rendered.image.width >= W


def test_explicit_line_breaks_are_kept():
    rendered = render.render_text("7:02 PM\nSun Dec 20", W, H)
    assert rendered.lines == ("7:02 PM", "Sun Dec 20")
    assert not rendered.scroll


def test_empty_text_is_rejected():
    with pytest.raises(ValueError):
        render.render_text("   ", W, H)


def test_overlong_scroll_is_rejected():
    with pytest.raises(render.TextDoesNotFit):
        render.render_text("word " * 2000, W, H)


def test_rgb444_is_column_major_two_bytes_per_pixel():
    image = Image.new("RGB", (2, 2), (0, 0, 0))
    image.putpixel((0, 1), (255, 0, 0))
    image.putpixel((1, 0), (0, 255, 128))
    data = render.to_rgb444(image)
    assert data == bytes([0, 0, 15, 0, 0, 0xF6, 0, 0])


def test_clock_text_has_no_leading_zeros():
    now = datetime(2026, 12, 5, 19, 5)
    assert clock_text("{hour}:%M %p\\n%a %b {day}", now) == "7:05 PM\nSat Dec 5"
    assert clock_text("{hour}", datetime(2026, 1, 2, 0, 0)) == "12"


def test_split_emoji_keeps_clusters_together():
    assert render.split_emoji("hi \U0001F437\U0001F437!") == [
        (False, "hi "),
        (True, "\U0001F437"),
        (True, "\U0001F437"),
        (False, "!"),
    ]
    family = "\U0001F468\u200D\U0001F469\u200D\U0001F467"
    thumbs = "\U0001F44D\U0001F3FD"
    flag = "\U0001F1FA\U0001F1F8"
    assert render.split_emoji(family + thumbs + flag + "\u2764\uFE0F") == [
        (True, family),
        (True, thumbs),
        (True, flag),
        (True, "\u2764\uFE0F"),
    ]
    assert render.split_emoji("plain") == [(False, "plain")]


def test_emoji_are_drawn_in_colour_when_a_font_exists():
    if render._emoji_font() is None:
        pytest.skip("no colour emoji font on this machine")
    rendered = render.render_text("\U0001F437 \U0001F437 \U0001F437", W, H)
    assert rendered.image.size == (W, H)
    colours = {colour for _, colour in rendered.image.getcolors(maxcolors=100000)}
    # A pig is pink: expect pixels that are much redder than they are green.
    assert any(r > 180 and r - g > 40 for r, g, b in colours)


def test_colour_markers_split_and_reset():
    white = (255, 255, 255)
    assert render.split_colours("a {red}b{} c", white) == [
        (white, "a "),
        ((255, 0, 0), "b"),
        (white, " c"),
    ]
    # Braces that are not a colour stay as text.
    assert render.split_colours("{nope} x", white) == [(white, "{nope} x")]
    assert render.strip_colours("{#00ff00}up{}") == "up"


def test_colour_markers_change_the_drawn_colour():
    rendered = render.render_text("A {#00ff00}B", W, H)
    colours = {colour for _, colour in rendered.image.getcolors()}
    assert colours == {(0, 0, 0), (255, 255, 255), (0, 255, 0)}


def test_colour_carries_onto_a_wrapped_line():
    assert render._carry_colours(["{red}one", "two{}", "three"]) == [
        "{red}one",
        "{red}two{}",
        "three",
    ]


def test_only_markers_is_empty():
    with pytest.raises(ValueError):
        render.render_text("{red}{}", W, H)


def test_icon_is_drawn_large_at_the_left():
    if render._emoji_font() is None:
        pytest.skip("no colour emoji font on this machine")
    rendered = render.render_text("{icon:\u2600\ufe0f}Sunny\n72 degrees", W, H)
    assert rendered.lines == ("Sunny", "72 degrees")
    left = rendered.image.crop((0, 0, 24, H))
    # The sun fills most of the sign's height at the left edge.
    box = left.point(lambda v: 255 if v > 40 else 0).getbbox()
    assert box is not None and box[3] - box[1] >= H - 6


def test_icon_falls_back_inline_when_scrolling():
    rendered = render.render_text("{icon:\u2600\ufe0f}Sunny", W, H, layout="scroll")
    assert rendered.scroll
    assert render.split_icon("{icon:X}rest") == ("X", "rest")
    assert render.split_icon("no icon") == ("", "no icon")


def test_every_listed_emoji_is_kept_whole():
    from led_sign import emoji

    for group in emoji.all_emoji()["groups"]:
        for entry in group["emoji"]:
            for item, _name in [entry[:2], *(entry[2] if len(entry) > 2 else [])]:
                assert render.split_emoji(item) == [(True, item)], _name


def test_digits_and_symbols_stay_text_unless_asked():
    assert render.split_emoji("Call 1-800 #1 \u25b22% \u00a9 2026") == [
        (False, "Call 1-800 #1 \u25b22% \u00a9 2026")
    ]
    assert render.split_emoji("1\ufe0f\u20e3 \u00a9\ufe0f") == [
        (True, "1\ufe0f\u20e3"),
        (False, " "),
        (True, "\u00a9\ufe0f"),
    ]


def test_joined_emoji_draw_as_one_picture():
    if render._emoji_shaper() is None:
        pytest.skip("no colour emoji font with a shaper on this machine")
    flag, thumb, family = "\U0001f1fa\U0001f1f8", "\U0001f44d\U0001f3fd", "\U0001f468\u200d\U0001f469\u200d\U0001f467"
    for item in (flag, thumb, family, "1\ufe0f\u20e3"):
        assert render.emoji_is_drawable(item)
        glyph = render._emoji_glyph(item)
        assert glyph is not None and glyph.width <= glyph.height * 1.5
    assert not render.emoji_is_drawable("\U0001f1fa")  # half a flag


def test_twoline_layout_scrolls_long_text_on_two_lines():
    text = "{#ff8800}BBC{} City council approves the new harbor bridge after a decade of debate"
    one = render.render_text(text, 144, 24, layout="auto")
    two = render.render_text(text, 144, 24, layout="twoline")
    assert one.scroll and two.scroll
    assert len(two.lines) == 2 and two.image.height == 24
    assert two.image.width < one.image.width / 2
    # The lines are about the same length, and no word is lost.
    assert " ".join(render.strip_colours(line) for line in two.lines) == render.strip_colours(text)
    assert abs(len(render.strip_colours(two.lines[0])) - len(render.strip_colours(two.lines[1]))) < 12
    # Text that fits stays still, and one long word cannot be split.
    assert not render.render_text("Hello", 144, 24, layout="twoline").scroll
    assert len(render.render_text("W" * 60, 144, 24, layout="twoline").lines) == 1


def test_split_screens_makes_still_two_line_screens():
    text = "{#ff8800}BBC{} City council approves the new harbor bridge after a decade of debate"
    screens = render.split_screens(text, 144, 24)
    assert len(screens) >= 2
    assert " ".join(render.strip_colours(s).replace("\n", " ") for s in screens) == render.strip_colours(text)
    for screen in screens:
        assert screen.count("\n") <= 1
        assert not render.render_text(screen, 144, 24).scroll
    assert render.split_screens("Hi there", 144, 24) == ["Hi there"]
    assert render.split_screens("W" * 80, 144, 24) == ["W" * 80]


def test_render_image_fits_fills_stretches_and_scrolls():
    from io import BytesIO
    from PIL import Image

    wide = Image.new("RGB", (800, 100), (255, 0, 0))
    buffer = BytesIO()
    wide.save(buffer, format="PNG")
    source = render.open_image(buffer.getvalue())

    fit = render.render_image(source, 144, 24, "fit", "blue")
    assert fit.image.size == (144, 24) and not fit.scroll
    assert fit.image.getpixel((72, 12)) == (255, 0, 0)
    assert fit.image.getpixel((72, 0)) == (0, 0, 255)  # bars above and below: 800x100 becomes 144x18
    fill = render.render_image(source, 144, 24, "fill")
    assert fill.image.size == (144, 24) and fill.image.getpixel((0, 0)) == (255, 0, 0)
    assert render.render_image(source, 144, 24, "stretch").image.getpixel((143, 23)) == (255, 0, 0)
    scroll = render.render_image(source, 144, 24, "scroll")
    assert scroll.scroll and scroll.image.size == (192, 24)
    tall = render.render_image(Image.new("RGB", (10, 100), "white"), 144, 24, "scroll")
    assert not tall.scroll and tall.image.size == (144, 24)

    for bad in (b"not a picture", b""):
        with pytest.raises(ValueError):
            render.open_image(bad)
    with pytest.raises(ValueError):
        render.render_image(source, 144, 24, "sideways")


def test_road_names_are_drawn_as_route_markers():
    for kind, number in (("I", "270"), ("US", "40"), ("MD", "27")):
        shield = render.road_shield(kind, number, 22)
        assert shield.height == 22 and 22 <= shield.width <= 26
    blue = render.road_shield("I", "70", 22).convert("RGB").getpixel((5, 12))
    assert blue[2] > 150 and blue[0] < 60
    still = render.render_text("{icon:I-270}South to I-370\n23 min 65 mph", 144, 24)
    assert not still.scroll
    red = still.image.convert("RGB").getpixel((12, 3))  # the shield's red band
    assert red[0] > 150 and red[2] < 100


def test_temperature_graph_marks_now_and_runs_warm_to_cool():
    hours = [30, 29, 28, 27, 27, 26, 27, 30, 34, 38, 42, 45, 47, 48, 48, 46, 43, 40, 37, 35, 33, 32, 31, 30]
    image = render.temperature_graph(hours, 13, 108, 24)
    assert image.size == (108, 24)
    colours = set(image.get_flattened_data()) if hasattr(image, "get_flattened_data") else set(image.getdata())
    assert (255, 255, 255) in colours and (0x55, 0xAA, 0xFF) in colours
    assert any(r > 200 and b < 80 for r, g, b in colours)  # the warm end of the line
    flat = render.temperature_graph([40.0] * 24, 0, 144, 24)
    assert flat.size == (144, 24)
    with pytest.raises(ValueError):
        render.temperature_graph([40.0], 0, 144, 24)
