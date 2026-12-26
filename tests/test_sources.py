import asyncio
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


# --- news -------------------------------------------------------------------

RSS = b"""<?xml version="1.0"?>
<rss version="2.0"><channel><title>Example &amp; Co News</title>
<item><title>Ravens win &lt;b&gt;big&lt;/b&gt; {again}</title></item>
<item><title><![CDATA[Council   votes on
 bridge]]></title></item>
<item><title>Ravens win &lt;b&gt;big&lt;/b&gt; {again}</title></item>
<item><description>no title</description></item>
</channel></rss>"""

ATOM = b"""<feed xmlns="http://www.w3.org/2005/Atom"><title>Atom Site</title>
<entry><title type="html">Brave new &amp;amp; bold</title></entry>
<entry><title>Raven sighted downtown</title></entry></feed>"""


def test_parse_feed_reads_rss_and_cleans_titles():
    name, titles = sources.parse_feed(RSS)
    assert name == "Example & Co News"
    # Tags and repeats go, and braces cannot be read as colour markers.
    assert titles == ["Ravens win big (again)", "Council votes on bridge"]


def test_parse_feed_reads_atom():
    assert sources.parse_feed(ATOM) == ("Atom Site", ["Brave new & bold", "Raven sighted downtown"])


def test_parse_feed_rejects_other_documents():
    for data in (b"<html><body>hi</body></html>", b"not xml at all"):
        with pytest.raises(sources.SourceError):
            sources.parse_feed(data)


def test_parse_feed_shortens_long_headlines():
    data = b"<rss><channel><item><title>" + b"word " * 80 + b"</title></item></channel></rss>"
    (title,) = sources.parse_feed(data)[1]
    assert len(title) <= sources.MAX_HEADLINE_LENGTH and title.endswith("word...")


def test_parse_feeds_takes_names_and_addresses():
    feeds = sources.parse_feeds("bbc, hacker news\nhttps://example.com/a,b.xml; NPR; BBC")
    assert [feed.name for feed in feeds] == ["BBC", "Hacker News", "", "NPR"]
    assert feeds[2].url == "https://example.com/a,b.xml"


@pytest.mark.parametrize("text", ["", "Daily Planet", "file:///etc/passwd", "ftp://example.com/x", "https://"])
def test_parse_feeds_rejects(text):
    with pytest.raises(ValueError):
        sources.parse_feeds(text)


def test_mentions_matches_whole_words_only():
    assert sources._mentions("New AI rules", ["ai"])
    assert not sources._mentions("Rain again", ["ai"])
    assert sources._mentions("The City Council met", sources.parse_words("Ravens, city  council"))


def test_news_text():
    items = [sources.Headline("BBC", "One"), sources.Headline("NPR", "Two")]
    assert sources.headline_text(items[0]) == "{#ff8800}BBC{} One"
    assert sources.headline_text(items[0], show_source=False) == "One"
    assert "BBC" in sources.news_ticker_text(items) and "NPR" in sources.news_ticker_text(items)
    assert "BBC" not in sources.news_ticker_text(items, show_source=False)


def test_fetch_headlines_takes_turns_filters_and_survives_a_bad_feed(monkeypatch):
    feeds = {
        "a": [sources.Headline("A", t) for t in ("A1 ravens", "A2", "A3 ravens")],
        "b": [sources.Headline("B", t) for t in ("B1", "B2 Ravens")],
    }

    async def fake_fetch(_session, feed):
        if feed.url == "bad":
            raise sources.SourceError("No headlines from bad: down.")
        return feeds[feed.url]

    monkeypatch.setattr(sources, "fetch_feed", fake_fetch)
    wanted = [sources.Feed("A", "a"), sources.Feed("", "bad"), sources.Feed("B", "b")]

    def titles(**kwargs):
        found = asyncio.run(sources.fetch_headlines(None, wanted, **kwargs))
        return [item.title for item in found]

    assert titles(count=3) == ["A1 ravens", "B1", "A2"]
    assert titles(count=5, only=["ravens"]) == ["A1 ravens", "B2 Ravens", "A3 ravens"]
    assert titles(count=9, skip=["ravens"]) == ["A2", "B1"]
    with pytest.raises(sources.SourceError, match="filtered"):
        titles(only=["orioles"])
    with pytest.raises(sources.SourceError, match="down"):
        asyncio.run(sources.fetch_headlines(None, [sources.Feed("", "bad")]))


def test_holiday_emoji():
    from datetime import date

    assert sources.holiday_emoji(date(2026, 12, 25)) == "\U0001f384"
    assert sources.holiday_emoji(date(2026, 12, 24)) == "\U0001f385"
    assert sources.holiday_emoji(date(2027, 10, 31)) == "\U0001f383"
    assert sources.holiday_emoji(date(2026, 11, 26)) == "\U0001f983"  # Thanksgiving 2026
    assert sources.holiday_emoji(date(2027, 11, 25)) == "\U0001f983"
    assert sources.holiday_emoji(date(2027, 3, 28)) == "\U0001f423"  # Easter 2027
    assert sources.holiday_emoji(date(2026, 4, 5)) == "\U0001f423"
    assert sources.holiday_emoji(date(2026, 12, 22)) == ""


def test_hourly_texts_put_four_hours_on_a_page():
    from datetime import datetime as dt, timedelta

    start = dt(2026, 12, 22, 22)
    hours = tuple(
        sources.HourOutlook(start + timedelta(hours=n), 40.4 + n, 0, n > 8) for n in range(36)
    )
    forecast = sources.Forecast("Baltimore", "F", 52, 34, 0, None, (), hours)
    every = sources.hourly_texts(forecast)
    assert len(every) == 9 and all(page.count("{col}") == 3 for page in every)
    assert every[0].startswith("10PM\n") and "{#ff8800}40\u00b0{}" in every[0]
    assert "{col}12AM\n" in every[0]
    for page in every:
        assert not render.render_text(page, 144, 24).scroll
    third = sources.hourly_texts(forecast, 3)
    assert len(third) == 3 and third[0].split("{col}")[1].startswith("1AM\n")
    assert len(sources.hourly_texts(forecast, 2)) == 5
    with pytest.raises(ValueError):
        sources.hourly_texts(forecast, 5)


def test_daylight_text():
    from datetime import datetime as dt

    sun = sources.Sun("DC", dt(2026, 12, 22, 7, 23), dt(2026, 12, 22, 16, 50), (33960.0, 34085.0))
    assert sources.daylight_text(sun) == "{icon:\u2600\ufe0f}Today 9h 26m\nTmw 9h 28m {#ff8800}+2m{}"
    same = sources.Sun("DC", sun.sunrise, sun.sunset, (33960.0, 33965.0))
    assert sources.daylight_text(same).endswith("Tmw 9h 26m")
    shorter = sources.Sun("DC", sun.sunrise, sun.sunset, (36000.0, 35880.0))
    assert sources.daylight_text(shorter).endswith("Tmw 9h 58m {#55aaff}-2m{}")
    assert not render.render_text(sources.daylight_text(shorter), 144, 24).scroll
    with pytest.raises(sources.SourceError):
        sources.daylight_text(sources.Sun("DC", sun.sunrise, sun.sunset))


def test_alert_text_says_when_it_ends():
    from datetime import datetime

    now = datetime(2026, 12, 25, 9, 0)
    today = sources.alert_text(sources.Alert("Winter Storm Warning", datetime(2026, 12, 25, 18, 0)), now)
    later = sources.alert_text(sources.Alert("Flood Watch", datetime(2026, 12, 26, 6, 30)), now)
    assert today == "{icon:\u26a0\ufe0f}{#ff0000}Winter Storm Warning{}\nuntil 6 PM"
    assert later.endswith("\nuntil Sat 6:30 AM")
    assert "\n" not in sources.alert_text(sources.Alert("Dense Fog Advisory", None), now)


def test_hourly_pages_can_stop_at_twelve_hours_with_fewer_columns():
    from datetime import datetime, timedelta

    hours = tuple(
        sources.HourOutlook(datetime(2026, 12, 25, 9) + timedelta(hours=n), 40 + n, 3, True)
        for n in range(36)
    )
    forecast = sources.Forecast("Here", "F", 52, 34, 63, 80, (), hours)
    pages = sources.hourly_texts(forecast, 2, 12, 3)
    assert len(pages) == 2 and all(page.count("{col}") == 2 for page in pages)
    assert pages[0].startswith("9AM") and "7PM" in pages[1]


def test_wind_page_has_speed_direction_gusts_and_wind_chill():
    cold = sources.Weather("Here", 32, 35, 28, 3, True, "F", wind=12, gusts=25, wind_from=315)
    assert round(cold.wind_chill) == 23
    assert sources.wind_text(cold) == (
        "{icon:\U0001F4A8}Wind 12 mph NW\nGusts 25 {#55aaff}Feels 23\u00b0{}"
    )
    warm = sources.Weather("Here", 70, 75, 60, 0, True, "F", wind=12, gusts=10, wind_from=0)
    assert warm.wind_chill is None
    assert sources.wind_text(warm) == "{icon:\U0001F4A8}Wind 12 mph N"
    still = sources.Weather("Here", 20, 25, 10, 0, True, "F")
    assert still.wind_chill is None and sources.wind_text(still).endswith("Wind calm")
    metric = sources.Weather("Here", 0, 2, -3, 3, True, "C", wind=12, gusts=12, wind_from=180)
    assert sources.wind_text(metric).startswith("{icon:\U0001F4A8}Wind 19 km/h S\n")
    assert round(metric.wind_chill) == -5


def test_traffic_text_and_filters():
    assert sources.parse_roads("i270, md 27; US-40") == ["I-270", "MD 27", "US 40"]
    with pytest.raises(ValueError):
        sources.parse_roads("Main Street")
    times = [
        sources.TravelTime("I-270 North, I-370 to I-70", 23, 65, 23.1),
        sources.TravelTime("I-270 South, I-70 to I-370", 41, 28, 23.3),
    ]
    (picked,) = sources.pick_travel_times(times, ["i-270 south"])
    assert picked.road == "I-270"
    assert sources.travel_time_text(picked) == (
        "{icon:I-270}South to I-370\n{#ff0000}41 min{} 28 mph"
    )
    with pytest.raises(sources.SourceError):
        sources.pick_travel_times(times, ["I-95 North"])

    start = sources.Place("Mount Airy", 39.39, -77.17)
    end = sources.Place("Gaithersburg", 39.14, -77.20)
    near = sources.Incident("Collision", "I-270", "South at MM 22.0", "1 of 3 lanes closed", 39.25, -77.28)
    other_road = sources.Incident("Collision", "MD 355", "North at MM 12", "", 39.2, -77.25)
    far = sources.Incident("Collision", "I-270", "South at I-495", "", 38.2, -77.1)
    everything = [near, other_road, far]
    assert sources.incidents_between(everything, start, end, ["I-270"], 15) == [near]
    assert sources.incidents_between(everything, start, end, [], 15) == [near, other_road]
    assert sources.incident_text(near) == (
        "{icon:I-270}{#ff0000}Collision{}\nSouth at MM 22.0, 1 of 3 lanes closed"
    )
    assert "No incidents" in sources.no_incidents_text(["I-270"])


def test_incident_feed_skips_notices_and_tidies_places(monkeypatch):
    feed = {"data": [
        {"incidentType": "Other", "name": "Weather Service Event @ MD 2 SOUTH AT JOYCE LA",
         "lanesStatus": "", "closed": False, "lat": 39.0, "lon": -76.5},
        {"incidentType": "Police Activity", "name": "Incident @ I-70 WEST AT MM 49.0 (X)",
         "lanesStatus": "Westbound-right Shoulder closed", "closed": False, "lat": 39.4, "lon": -77.4},
        {"incidentType": "Collision", "name": "Incident @ I-95 INNER LOOP PAST AUTH RD (MM 8.0)",
         "lanesStatus": "1/4 Inner Loop-right Traffic Lane, right Shoulder closed", "closed": False,
         "lat": 38.8, "lon": -76.9},
    ]}

    async def get_json(session, url, **params):
        return feed

    monkeypatch.setattr(sources, "_get_json", get_json)
    found = asyncio.run(sources.fetch_incidents(None))
    assert [(i.kind, i.road, i.where, i.lanes) for i in found] == [
        ("Police Activity", "I-70", "West at MM 49.0", "shoulder closed"),
        ("Collision", "I-95", "Inner Loop past Auth Rd", "1 of 4 lanes closed"),
    ]
