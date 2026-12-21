from datetime import datetime, timezone

import pytest

from led_sign import render, sources


def test_parse_symbols():
    assert sources.parse_symbols("aapl, msft  nvda;aapl") == ["AAPL", "MSFT", "NVDA"]
    assert sources.parse_symbols(["brk.b", "^gspc"]) == ["BRK.B", "^GSPC"]
    with pytest.raises(ValueError):
        sources.parse_symbols("  ")
    with pytest.raises(ValueError):
        sources.parse_symbols("AAPL $(whoami)")


def test_ticker_text_colours_the_change():
    quotes = [
        sources.Quote("UP", 110.0, 100.0),
        sources.Quote("DOWN", 90.0, 100.0),
        sources.Quote("NEW", 5.0, None),
    ]
    text = sources.ticker_text(quotes)
    assert "UP 110.00 {#00ff00}\u25b210.00%{}" in text
    assert "DOWN 90.00 {#ff0000}\u25bc10.00%{}" in text
    assert text.endswith("NEW 5.00")
    render.render_text(text, 144, 24, layout="scroll")  # it must be drawable


def test_parse_places():
    assert sources.parse_places("Baltimore, Maryland; 90210\nLondon") == [
        "Baltimore, Maryland",
        "90210",
        "London",
    ]
    with pytest.raises(ValueError):
        sources.parse_places(" ; ")
    with pytest.raises(ValueError):
        sources.parse_places(";".join(["x"] * 9))


def test_weather_text_has_icon_place_and_range():
    weather = sources.Weather("Baltimore", 39.4, 50.2, 26.1, 3, True, "F")
    text = sources.weather_text(weather)
    assert text.startswith("{icon:\u2601\ufe0f}Baltimore 39\u00b0F\n")
    assert "H50\u00b0" in text and "L26\u00b0" in text
    rendered = render.render_text(text, 144, 24)
    assert rendered.image.size == (144, 24)
    assert not rendered.scroll


def test_unknown_weather_code_has_no_icon():
    weather = sources.Weather("X", 1, 2, 0, 1234, True, "C")
    assert sources.weather_text(weather).startswith("X 1\u00b0C\n")


def test_world_clock_text():
    places = [sources.ClockPlace("UTC", "UTC"), sources.ClockPlace("Tokyo", "Asia/Tokyo")]
    now = datetime(2026, 12, 21, 0, 5, tzinfo=timezone.utc)
    assert sources.world_clock_text(places, now) == (
        "{#55aaff}UTC{} 12:05 AM    {#55aaff}Tokyo{} 9:05 AM"
    )
