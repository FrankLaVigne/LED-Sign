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


def _forecast(code=3, chance=4):
    from datetime import date

    days = tuple(
        sources.DayOutlook(date(2026, 12, 21 + i), 52.4 - i, 33.7, c) for i, c in enumerate((3, 61, 0))
    )
    return sources.Forecast("Baltimore", "F", 52.4, 33.7, code, chance, days)


def test_next_day_text_names_rain_snow_or_the_sky():
    assert sources.next_day_text(_forecast()) == (
        "{icon:\u2601\ufe0f}Baltimore 24h\n{#ff8800}H52\u00b0{} {#55aaff}L34\u00b0{} Cloudy"
    )
    assert sources.next_day_text(_forecast(63, 80)).endswith("Rain 80%")
    assert sources.next_day_text(_forecast(73, 60)).endswith("Snow 60%")
    assert sources.next_day_text(_forecast(95, 60)).endswith("Storm 60%")
    assert sources.next_day_text(_forecast(63, None)).endswith("Rain")


def test_the_roughest_weather_is_picked():
    assert max([0, 3, 61, 2], key=sources._roughness) == 61
    assert max([82, 71, 3], key=sources._roughness) == 71
    assert max([75, 95, 65], key=sources._roughness) == 95


def test_outlook_is_three_columns_that_fit():
    text = sources.outlook_text(_forecast())
    assert text.count("{col}") == 2
    assert text.startswith("Mon \u2601\ufe0f\n{#ff8800}52\u00b0{} {#55aaff}34\u00b0{}{col}Tue")
    rendered = render.render_text(text, 144, 24)
    assert not rendered.scroll and rendered.image.size == (144, 24)
    assert rendered.lines[0].startswith("Mon") and len(rendered.lines) == 6
    # Each third of the sign has something lit in it.
    for third in range(3):
        assert rendered.image.crop((third * 48, 0, third * 48 + 48, 24)).getbbox()
    assert render.render_text(text, 144, 24, layout="scroll").scroll


def test_columns_that_do_not_fit_scroll_instead():
    long = "{col}".join(["a very long column of words indeed"] * 3)
    assert render.render_text(long, 144, 24).scroll
    with pytest.raises(render.TextDoesNotFit):
        render.render_text(long, 144, 24, layout="static")


def test_world_clock_pages():
    names = ["UTC", "DC", "London", "Tokyo"]
    zones = ["UTC", "America/New_York", "Europe/London", "Asia/Tokyo"]
    places = [sources.ClockPlace(n, z) for n, z in zip(names, zones)]
    now = datetime(2026, 12, 21, 0, 5, tzinfo=timezone.utc)
    pages = sources.world_clock_columns([places[1:2], [places[0], *places[2:]]], now)
    assert pages == [
        "{#55aaff}DC{} 7:05 PM\nSun Dec 20",
        "{#55aaff}UTC{}\n12:05 AM{col}{#55aaff}London{}\n12:05 AM{col}{#55aaff}Tokyo{}\n9:05 AM",
    ]
    for page in pages:
        assert not render.render_text(page, 144, 24).scroll


def test_places_are_shared_out_evenly_or_grouped_by_line():
    assert [len(p) for p in sources.share_out(list(range(7)))] == [3, 2, 2]
    assert [len(p) for p in sources.share_out(list(range(4)))] == [2, 2]
    assert [len(p) for p in sources.share_out(list(range(3)))] == [3]
    assert sources.share_out([]) == []
    assert sources.parse_place_groups("a; b; c; d") == [["a", "b"], ["c", "d"]]
    assert sources.parse_place_groups("DC\nUTC; London; Tokyo\n\nNYC") == [
        ["DC"], ["UTC", "London", "Tokyo"], ["NYC"]
    ]
    assert sources.parse_place_groups(["DC", "UTC; London"]) == [["DC"], ["UTC", "London"]]
    assert sources.parse_place_groups("a\nb; c; d; e") == [["a"], ["b", "c"], ["d", "e"]]
    with pytest.raises(ValueError):
        sources.parse_place_groups(" \n ; ")
    with pytest.raises(ValueError):
        sources.parse_place_groups("; ".join(["x"] * 16))


def test_short_place_names():
    assert sources.short_place_names("Frankfurt am Main")[:2] == ["Frankfurt am Main", "Frankfurt"]
    assert "SF" in sources.short_place_names("San Francisco")
    assert sources.short_place_names("UTC")[0] == "UTC"


def test_moon_phase_matches_known_moons():
    def at(text):
        return sources.moon_phase(datetime.fromisoformat(text).replace(tzinfo=timezone.utc))

    eclipse = at("2024-04-08 18:20")  # a solar eclipse, so a new moon
    assert (eclipse.name, eclipse.lit, eclipse.next_name) == ("New moon", 0, "Full")
    full = at("2025-03-14 06:55")  # a lunar eclipse, so a full moon
    assert (full.name, full.lit, full.next_name) == ("Full moon", 100, "New")
    waxing = at("2026-12-21 00:00")
    assert waxing.name == "Waxing gibbous" and waxing.next_name == "Full"
    assert str(waxing.next_date) == "2026-12-24"
    text = sources.moon_text(waxing)
    assert text.startswith("{icon:\U0001F314}Waxing gibbous\n") and text.endswith("{#55aaff}Full Dec 24{}")
    assert not render.render_text(text, 144, 24).scroll


def test_tide_text_shows_the_next_high_and_low_in_order():
    tides = [
        sources.Tide(datetime(2026, 12, 20, 2, 6), True),
        sources.Tide(datetime(2026, 12, 20, 8, 21), False),
        sources.Tide(datetime(2026, 12, 20, 15, 18), True),
        sources.Tide(datetime(2026, 12, 20, 22, 30), False),
    ]
    assert sources.tide_text("Baltimore", tides, datetime(2026, 12, 20, 9, 0)) == (
        "{icon:\U0001F30A}Baltimore tide\n{#ff8800}H 3:18p{} {#55aaff}L 10:30p{}"
    )
    assert sources.tide_text("B", tides, datetime(2026, 12, 20, 16, 0)).endswith("\n{#55aaff}L 10:30p{}")
    with pytest.raises(sources.SourceError):
        sources.tide_text("B", tides, datetime(2026, 12, 21))


def test_sun_text_fits():
    sun = sources.Sun("San Francisco", datetime(2026, 12, 20, 7, 20), datetime(2026, 12, 20, 16, 53))
    text = sources.sun_text(sun)
    assert "{#ff8800}7:20a{} - {#55aaff}4:53p{}" in text
    assert not render.render_text(text, 144, 24).scroll


def test_distance():
    assert 55 < sources._distance_km(39.29, -76.61, 38.90, -77.04) < 60  # Baltimore to DC
