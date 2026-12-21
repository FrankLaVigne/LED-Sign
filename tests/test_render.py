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
    assert clock_text("{hour}", datetime(2026, 1, 1, 0, 0)) == "12"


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
