import asyncio
from datetime import date, datetime, timedelta

import pytest

from led_sign import controller as ctl
from led_sign import sources
from tests import fakes


def make():
    fakes.reset()
    return ctl.SignController(find_sign=fakes.find_sign, make_sign=fakes.FakeSign)


def run(coro):
    return asyncio.run(coro)


def test_show_message_sends_and_reports():
    async def go():
        c = make()
        rendered = await c.show_message("Hello")
        status = c.status()
        await c.close()
        return rendered, status

    rendered, status = run(go())
    assert not rendered.scroll
    assert len(fakes.FakeSign.sent) == 1
    assert status["mode"] == "message"
    assert status["text"] == "Hello"
    assert status["sign"]["width"] == 144
    assert status["error"] == ""


def test_same_message_twice_is_not_refused():
    async def go():
        c = make()
        await c.show_message("Hello")
        await c.show_message("Hello")
        await c.show_message("Hello there, this one is long enough to scroll", ctl.Style(layout="scroll"))
        await c.show_message("Hello there, this one is long enough to scroll", ctl.Style(layout="scroll"))
        await c.close()

    run(go())
    starts = [t.start for t in fakes.FakeSign.sent]
    assert len(starts) == 4
    assert len(set(starts)) == 4


def test_bad_input_is_rejected_before_sending():
    async def go():
        c = make()
        with pytest.raises(ValueError):
            await c.show_message("   ")
        with pytest.raises(ValueError):
            await c.show_message("Hi", ctl.Style(color="nope"))
        with pytest.raises(ValueError):
            await c.show_message("Hi", ctl.Style(speed=999))
        with pytest.raises(ValueError):
            await c.show_message("x" * 501)
        with pytest.raises(ValueError):
            await c.start_countdown("2020-01-01", "Past")
        with pytest.raises(ValueError):
            await c.start_stocks("not a symbol!")
        await c.close()

    run(go())
    assert fakes.FakeSign.sent == []


def test_clock_mode_runs_then_stops():
    async def go():
        c = make()
        await c.start_clock()
        running = c.status()
        await c.stop()
        stopped = c.status()
        await c.close()
        return running, stopped

    running, stopped = run(go())
    assert running["mode"] == "clock"
    assert "\n" in running["text"]
    assert stopped["mode"] == "idle"


def test_pages_take_turns(monkeypatch):
    monkeypatch.setattr(ctl, "MIN_DWELL", 0.01)

    async def go():
        c = make()

        async def pages():
            return ["ONE", "TWO", "THREE"]

        await c._run_mode("weather", "test", ctl.Style(), pages, lambda: 999, dwell=0.01)
        first = c.status()
        await asyncio.sleep(0.2)
        later = c.status()
        await c.close()
        return first, later

    first, later = run(go())
    assert first["text"] == "ONE"
    assert first["pages"] == 3
    assert later["pages"] == 3
    assert len(fakes.FakeSign.sent) >= 4


def test_failed_start_leaves_mode_idle(monkeypatch):
    async def no_quotes(session, symbols):
        return [], list(symbols)

    monkeypatch.setattr(sources, "fetch_quotes", no_quotes)

    async def go():
        c = make()
        await c.start_clock()
        with pytest.raises(sources.SourceError):
            await c.start_stocks("NOPE")
        status = c.status()
        await c.close()
        return status

    assert run(go())["mode"] == "idle"


def test_clock_and_countdown_text():
    assert ctl.clock_text("{hour}:%M %p\\n%a %b {day}", datetime(2026, 12, 5, 19, 5)) == "7:05 PM\nSat Dec 5"
    today = date(2026, 12, 20)
    assert ctl.countdown_text(date(2026, 12, 25), "Christmas", today) == "{icon:\U0001f384}5 days until\nChristmas"
    assert ctl.countdown_text(date(2026, 12, 21), "Party", today) == "1 day until\nParty"
    assert ctl.countdown_text(today, "Party", today) == "Today:\nParty"
    assert ctl.countdown_text(date(2026, 12, 26), "", today) == "6 days to go"
    # A holiday puts its emoji next to the day on the clock, and at the left of a countdown to it.
    assert ctl.clock_text("%H:%M", datetime(2026, 12, 24, 9, 0)) == "\U0001f385 09:00"
    assert ctl.clock_text(ctl.DEFAULT_CLOCK_FORMAT, datetime(2026, 10, 31, 9, 0)) == "9:00 AM\n\U0001f383 Sat Oct 31"
    assert ctl.countdown_text(date(2026, 12, 25), "\U0001f384 Xmas", today) == "5 days until\n\U0001f384 Xmas"
    assert ctl.countdown_text(date(2026, 12, 18), "Party", today) == "2 days since\nParty"


def test_overlapping_starts_leave_only_one_mode_running(monkeypatch):
    """Two live modes started at once must not leave one that cannot be stopped."""
    monkeypatch.setattr(ctl, "MIN_DWELL", 0.01)

    async def go():
        c = make()

        def slow(name):
            async def pages():
                await asyncio.sleep(0.05)  # like a slow weather lookup
                return [f"{name} ONE", f"{name} TWO"]

            return pages

        first = asyncio.create_task(
            c._run_mode("weather", "a", ctl.Style(), slow("WEATHER"), lambda: 999, dwell=0.01)
        )
        await asyncio.sleep(0.01)
        second = asyncio.create_task(
            c._run_mode("stocks", "b", ctl.Style(), slow("STOCKS"), lambda: 999, dwell=0.01)
        )
        await asyncio.gather(first, second)
        await c.show_message("My message")
        sent_before = len(fakes.FakeSign.sent)
        await asyncio.sleep(0.2)
        status = c.status()
        sent_after = len(fakes.FakeSign.sent)
        await c.close()
        return status, sent_before, sent_after

    status, sent_before, sent_after = run(go())
    assert status["mode"] == "message"
    assert status["text"] == "My message"
    assert sent_after == sent_before  # nothing kept sending behind the message


def test_loop_mixes_pages_with_their_own_colours_and_times(monkeypatch):
    monkeypatch.setattr(ctl, "MIN_DWELL", 0.01)

    async def go():
        c = make()
        await c.start_loop(
            [
                {"type": "message", "text": "Open", "color": "#00ff00", "seconds": 0.01},
                {"type": "clock", "seconds": 0.01},
                {"type": "countdown", "date": "2999-01-01", "label": "Later", "seconds": 0.01},
            ],
            seconds=0.01,
        )
        first = c.status()
        await asyncio.sleep(0.15)
        later = c.status()
        await c.stop()
        sent = len(fakes.FakeSign.sent)
        await asyncio.sleep(0.05)
        after_stop = len(fakes.FakeSign.sent)
        await c.close()
        return first, later, sent, after_stop

    first, later, sent, after_stop = run(go())
    assert first["mode"] == "loop"
    assert first["text"] == "Open"
    assert first["style"]["color"] == "#00ff00"
    assert first["pages"] == 3
    assert sent >= 4  # it went round at least once
    assert after_stop == sent  # stop really stops
    assert later["mode"] == "loop"


def test_loop_rejects_bad_items():
    async def go():
        c = make()
        for items in ([], [{"type": "nope"}], [{"type": "message"}], ["clock"],
                      [{"type": "countdown", "date": "soon"}],
                      [{"type": "clock", "seconds": "long"}],
                      [{"type": "clock"}] * 13):
            with pytest.raises(ValueError):
                await c.start_loop(items)
        await c.close()

    run(go())
    assert fakes.FakeSign.sent == []


def test_weather_can_add_forecast_and_outlook_pages(monkeypatch):
    from datetime import date

    place = sources.Place("Baltimore", 39.29, -76.61)

    async def find_place(session, query):
        return place

    async def fetch_weather(session, place, unit):
        return sources.Weather("Baltimore", 40, 50, 30, 3, True, unit)

    async def fetch_forecast(session, place, unit):
        days = tuple(sources.DayOutlook(date(2026, 12, 21 + i), 50, 30, 3) for i in range(3))
        hours = tuple(
            sources.HourOutlook(datetime(2026, 12, 21, 9) + timedelta(hours=n), 40 + n, 3, True)
            for n in range(36)
        )
        return sources.Forecast("Baltimore", unit, 52, 34, 63, 80, days, hours)

    monkeypatch.setattr(sources, "find_place", find_place)
    monkeypatch.setattr(sources, "fetch_weather", fetch_weather)
    monkeypatch.setattr(sources, "fetch_forecast", fetch_forecast)
    monkeypatch.setattr(ctl, "MIN_DWELL", 0.01)

    async def go():
        c = make()
        await c.start_weather("Baltimore", forecast=True, outlook=True, dwell=0.01)
        first = c.status()
        seen = set()
        for _ in range(40):
            await asyncio.sleep(0.01)
            seen.add(c.status()["text"])
        await c.start_weather("Baltimore", hourly=True, hourly_step="3")
        assert c.pages == 4 and "with hourly" in c.detail  # now, then 12 hours in threes
        with pytest.raises(ValueError):
            await c.start_weather("Baltimore", hourly=True, hourly_step=4)
        await c.start_loop([{"type": "weather", "place": "x", "view": "outlook"}])
        outlook = c.status()
        with pytest.raises(ValueError):
            await c.start_loop([{"type": "weather", "place": "x", "view": "weekly"}])
        await c.close()
        return first, seen, outlook

    first, seen, outlook = run(go())
    assert first["pages"] == 3
    assert "next 24 hours and 3-day outlook" in first["detail"]
    assert any("Baltimore 24h" in text and "Rain 80%" in text for text in seen)
    assert any("{col}" in text for text in seen)
    assert "{col}" in outlook["text"]


def test_world_clock_in_columns_stands_still_and_takes_turns(monkeypatch):
    zones = {"Frankfurt am Main": "Europe/Berlin", "San Francisco": "America/Los_Angeles"}

    async def find_clock_place(session, query):
        return sources.ClockPlace(query, zones.get(query, "UTC"))

    monkeypatch.setattr(sources, "find_clock_place", find_clock_place)
    monkeypatch.setattr(ctl, "MIN_DWELL", 0.01)

    async def go():
        c = make()
        await c.start_world_clock(
            "UTC; Frankfurt am Main; San Francisco; Tel Aviv; Tokyo", columns=True, dwell=0.01
        )
        first = c.status()
        await asyncio.sleep(0.1)
        seen_two = len(fakes.FakeSign.sent) >= 2
        await c.start_world_clock("San Francisco\nUTC; Tokyo", columns=True)
        alone = c.status()
        await c.start_world_clock("UTC; Tokyo")
        scrolling = c.status()
        await c.close()
        return first, seen_two, scrolling, alone

    first, seen_two, scrolling, alone = run(go())
    assert first["pages"] == 2 and seen_two
    assert not first["scrolling"]
    assert first["text"].count("{col}") == 2
    assert alone["pages"] == 2
    assert alone["text"].startswith("{#55aaff}San Francisco{} ") and "{col}" not in alone["text"]
    assert "Frankfurt am Main" not in first["text"]  # shortened to fit its column
    assert "Frankfurt am Main" in first["detail"]
    assert scrolling["scrolling"] and scrolling["pages"] == 1


def test_weather_can_add_sun_tides_and_moon(monkeypatch):
    place = sources.Place("Baltimore", 39.29, -76.61, "America/New_York")
    station = sources.TideStation("1", "Fort McHenry", 39.27, -76.58)
    calls = []

    async def find_place(session, query):
        return place

    async def fetch_weather(session, place, unit):
        return sources.Weather("Baltimore", 40, 50, 30, 3, True, unit)

    async def fetch_sun(session, place):
        return sources.Sun("Baltimore", datetime(2026, 12, 20, 7, 22), datetime(2026, 12, 20, 16, 46), (33960.0, 34085.0))

    async def find_tide_station(session, place):
        calls.append("station")
        return station

    async def fetch_tides(session, station, start):
        return [
            sources.Tide(datetime(2999, 1, 1, 3, 5), True),
            sources.Tide(datetime(2999, 1, 1, 9, 13), False),
        ]

    for name, fake in (("find_place", find_place), ("fetch_weather", fetch_weather),
                       ("fetch_sun", fetch_sun), ("find_tide_station", find_tide_station),
                       ("fetch_tides", fetch_tides)):
        monkeypatch.setattr(sources, name, fake)
    monkeypatch.setattr(ctl, "MIN_DWELL", 0.01)

    async def go():
        c = make()
        await c.start_weather("Baltimore", daylight=True)
        assert c.pages == 2 and "with daylight" in c.detail
        await c.start_weather("Baltimore", sun=True, tides=True, moon=True, dwell=0.01)
        first = c.status()
        seen = set()
        for _ in range(60):
            await asyncio.sleep(0.01)
            seen.add(c.status()["text"])
        await c.start_loop([{"type": "moon"}, {"type": "weather", "place": "x", "view": "tides"},
                            {"type": "weather", "place": "x", "view": "sun"}])
        loop = c.status()
        await c.close()
        return first, seen, loop

    first, seen, loop = run(go())
    assert first["pages"] == 4
    assert "sun and tides and moon" in first["detail"]
    assert any(text.startswith("{icon:\U0001F305}Baltimore sun\n") and "7:22a" in text and "4:46p" in text for text in seen)
    assert any("Baltimore tide" in text and "H 3:05a" in text and "L 9:13a" in text for text in seen)
    assert any("moon" in text.lower() or "crescent" in text or "gibbous" in text or "quarter" in text for text in seen)
    assert loop["pages"] == 3
    assert calls == ["station", "station"]  # looked up when starting, not on every refresh


def test_news_gives_each_headline_a_turn_or_scrolls_them_all(monkeypatch):
    asked = {}

    async def fetch_headlines(_session, feeds, count, only, skip):
        asked.update(feeds=[feed.name for feed in feeds], count=count, only=only, skip=skip)
        return [sources.Headline("BBC", "First thing"), sources.Headline("NPR", "Second thing")]

    monkeypatch.setattr(sources, "fetch_headlines", fetch_headlines)

    async def go():
        fakes.reset()
        sign = ctl.SignController(find_sign=fakes.find_sign, make_sign=fakes.FakeSign)
        try:
            await sign.start_news("bbc, npr", count="2", only="Thing, other")
            turns = (sign.mode, sign.detail, sign.pages, sign.text)
            await sign.start_news("BBC", ticker=True, show_source=False)
            ticker = (sign.pages, sign.text, sign.scrolling)
            await sign.start_news("BBC", two_lines=True)
            assert sign.style.layout == "twoline"
            await sign.start_news("BBC", screens=True)
            assert sign.pages == 2 and not sign.scrolling and "\n" not in sign.text
            with pytest.raises(ValueError):
                await sign.start_news("BBC", screens=True, ticker=True)
            with pytest.raises(ValueError):
                await sign.start_news("BBC", count=99)
            with pytest.raises(ValueError):
                await sign.start_news("The Daily Planet")
            await sign.start_loop([{"type": "news", "feeds": "NPR"}])
            return turns, ticker, sign.text
        finally:
            await sign.close()

    turns, ticker, loop_text = asyncio.run(go())
    assert turns == ("news", "BBC, NPR", 2, "{#ff8800}BBC{} First thing")
    assert asked["count"] == 3 and asked["feeds"] == ["NPR"]  # the loop's own defaults
    assert ticker[0] == 1 and "First thing" in ticker[1] and "Second thing" in ticker[1]
    assert "BBC" not in ticker[1] and ticker[2] is True
    assert "NPR" in loop_text and "Second thing" in loop_text


def test_news_ticker_leaves_out_headlines_that_do_not_fit():
    sign = ctl.SignController(find_sign=fakes.find_sign, make_sign=fakes.FakeSign)
    items = [sources.Headline("Feed", f"{n} " + "long words " * 12) for n in range(12)]
    text = sign._news_ticker(items, True)
    assert text.startswith("{#ff8800}Feed{} 0 ") and len(text) <= ctl.MAX_TEXT_LENGTH
    assert "11 long" not in text


def test_quote_of_the_day_fills_still_screens_or_scrolls(monkeypatch):
    long = sources.DailyQuote("We are made of star stuff, and the cosmos is within us all", "Carl Sagan")

    async def fetch_daily_quote(_session):
        return long

    monkeypatch.setattr(sources, "fetch_daily_quote", fetch_daily_quote)

    async def go():
        sign = make()
        try:
            await sign.start_quote()
            screens = (sign.mode, sign.pages, sign.scrolling, sign.text)
            await sign.start_quote(view="scroll")
            scroll = (sign.pages, sign.scrolling, sign.text)
            with pytest.raises(ValueError):
                await sign.start_quote(view="sideways")
            await sign.start_loop([{"type": "quote"}])
            return screens, scroll, sign.text
        finally:
            await sign.close()

    screens, scroll, loop_text = run(go())
    assert screens[0] == "quote" and screens[1] >= 2 and screens[2] is False
    assert screens[3].startswith('"We are made')
    assert scroll == (1, True, sources.quote_text(long))
    assert scroll[2].endswith("{#ff8800}- Carl Sagan{}") and loop_text == scroll[2]


def test_daily_quote_falls_back_to_the_second_service(monkeypatch):
    async def get_json(_session, url, **_params):
        if url == sources.ZENQUOTES_URL:
            raise sources.SourceError("down")
        return {"quote": {"body": "\u201cStay {curious}.\u201d", "author": "Someone"}}

    monkeypatch.setattr(sources, "_get_json", get_json)
    assert run(sources.fetch_daily_quote(None)) == sources.DailyQuote("Stay (curious).", "Someone")


def test_pin_holds_the_time_and_temperature_beside_everything_else(monkeypatch):
    async def find_place(session, query):
        return sources.Place("Baltimore", 39.29, -76.61)

    async def fetch_weather(session, place, unit):
        return sources.Weather("Baltimore", 40.4, 50, 30, 3, True, unit)

    async def fetch_quotes(session, symbols):
        return [sources.Quote(symbol, 110.0, 100.0) for symbol in symbols], []

    monkeypatch.setattr(sources, "find_place", find_place)
    monkeypatch.setattr(sources, "fetch_weather", fetch_weather)
    monkeypatch.setattr(sources, "fetch_quotes", fetch_quotes)

    async def go():
        c = make()
        await c.show_message("Hello")
        whole = c.size
        await c.set_pin("left", "third", "Baltimore")
        when = datetime(2026, 12, 24, 19, 5)
        (pinned,) = c.pin_pictures(when)
        text = c._pin_text(when)
        size, status = c.size, c.status()
        await c.set_pin("right", "quarter", "", "F", "aapl, msft")
        stocks = c.size, c.pin_pictures(when), c.status()["pin"]["symbols"]
        long = await c.show_message("word " * 40)
        with pytest.raises(ValueError):
            await c.set_pin("top")
        await c.clear_pin()
        await c.close()
        return whole, size, pinned, text, status, long, c.size, stocks

    whole, size, pinned, text, status, long, after, stocks = run(go())
    assert whole == (144, 24) and size == (96, 24) and after == (144, 24)
    assert pinned.image.size == (48, 24) and pinned.side == "left" and not pinned.scroll
    assert text.startswith("7:05\n") and "40\u00b0" in text
    assert status["pin"] == {
        "side": "left", "size": "third", "place": "Baltimore", "unit": "F", "symbols": "",
        "edge": "line", "shade": "#001133",
    }
    area, (clock, tiles), symbols = stocks
    assert area == (72, 24) and symbols == "AAPL, MSFT"
    assert clock.side == "right" and tiles.side == "left"
    assert not tiles.scroll and tiles.width == 36 and tiles.image.size == (36, 24)
    assert long.scroll
    # the message, again for each of the two pins, the long one, and it again without
    assert len(fakes.FakeSign.sent) == 5


def test_stock_tiles_get_shorter_until_they_fit():
    up = sources.stock_tile_texts(sources.Quote("AAPL", 110.0, 100.0))
    down = sources.stock_tile_texts(sources.Quote("GOOGL", 90.0, 100.0))
    flat = sources.stock_tile_texts(sources.Quote("IBM", 100.0, 100.0))
    assert up[0] == f"{{{sources.UP}}}AAPL{{}}\n+10.00%"
    assert down[0] == f"{{{sources.DOWN}}}GOOGL{{}}\n-10.00%"
    assert down[-1].endswith("\n-10%")
    assert flat[0] == f"{{{sources.UNCHANGED}}}IBM{{}}\n+0.00%"
    assert sources.stock_tile_texts(sources.Quote("X", 5.0, None))[-1] == "X"


def test_pinned_transfer_has_two_areas_side_by_side():
    from led_sign import lzss, protocol, render

    rendered = render.render_text("Hello", 108, 24, layout="static")
    still = render.render_text("7:05", 36, 24, layout="static").image
    wide = render.render_text("AAPL MSFT NVDA", 36, 24, layout="scroll").image
    captured = []
    real = protocol.program_transfer

    def spy(contents):
        captured.extend(contents)
        return real(contents)

    protocol.program_transfer, restore = spy, real
    try:
        ctl.build_transfer(rendered, fakes.INFO, 225, 1, [ctl.Pinned(still, "right", 36)])
        ctl.build_transfer(rendered, fakes.INFO, 225, 2, [ctl.Pinned(still, "left", 36)])
        narrow = render.render_text("Hello", 72, 24, layout="static")
        ctl.build_transfer(
            narrow, fakes.INFO, 225, 3,
            [ctl.Pinned(wide, "left", 36, scroll=True), ctl.Pinned(still, "right", 36)],
        )
    finally:
        protocol.program_transfer = restore

    def area(block):  # start column, width
        return int.from_bytes(block[13:15], "big"), int.from_bytes(block[17:19], "big")

    # mode byte: 2 scrolls, 1 stands still
    assert [block[21] for block in captured[4:]] == [1, 2, 1]
    assert [area(block) for block in captured] == [
        (0, 108), (108, 36), (36, 108), (0, 36), (36, 72), (0, 36), (108, 36)
    ]


def test_weather_alerts_lead_the_pages_and_the_current_page_can_go(monkeypatch):
    async def find_place(session, query):
        return sources.Place("Mount Airy", 39.37, -77.15)

    async def fetch_forecast(session, place, unit):
        hours = tuple(
            sources.HourOutlook(datetime(2026, 12, 25, 9) + timedelta(hours=n), 40 + n, 3, True)
            for n in range(36)
        )
        return sources.Forecast("Mount Airy", unit, 52, 34, 63, 80, (), hours)

    async def fetch_alerts(session, place):
        return [sources.Alert("Winter Storm Warning", None)]

    monkeypatch.setattr(sources, "find_place", find_place)
    monkeypatch.setattr(sources, "fetch_forecast", fetch_forecast)
    monkeypatch.setattr(sources, "fetch_alerts", fetch_alerts)

    async def go():
        c = make()
        await c.start_weather(
            "21771", hourly=True, hourly_step=2, hourly_hours=12, alerts=True, current=False
        )
        status = c.status()
        with pytest.raises(ValueError):
            await c.start_weather("21771", current=False)
        await c.close()
        return status

    status = run(go())
    assert "Winter Storm Warning" in status["text"]
    assert status["pages"] == 3  # the alert, then six columns four to a page
    assert "alerts" in status["detail"]


def test_traffic_shows_travel_times_then_incidents(monkeypatch):
    async def find_place(session, query):
        return sources.Place(query, 39.39 if query == "21771" else 39.14, -77.2)

    async def fetch_travel_times(session):
        return [sources.TravelTime("I-270 South, I-70 to I-370", 23, 65, 23.3)]

    incidents = [sources.Incident("Collision", "I-270", "South at MM 22.0", "", 39.25, -77.25)]

    async def fetch_incidents(session):
        return list(incidents)

    monkeypatch.setattr(sources, "find_place", find_place)
    monkeypatch.setattr(sources, "fetch_travel_times", fetch_travel_times)
    monkeypatch.setattr(sources, "fetch_incidents", fetch_incidents)

    async def go():
        c = make()
        await c.start_traffic()
        busy = c.status()
        incidents.clear()
        await c.start_traffic(routes="")
        quiet = c.status()
        with pytest.raises(ValueError):
            await c.start_traffic(roads="Main Street")
        await c.close()
        return busy, quiet

    busy, quiet = run(go())
    assert busy["mode"] == "traffic" and busy["pages"] == 2
    assert busy["text"].startswith("{icon:I-270}South to I-370")
    assert quiet["pages"] == 1 and "No incidents" in quiet["text"]


def test_pinned_area_edges():
    line = (0x77, 0x77, 0x77)
    right = ctl.pin_area(["7:05"], "right", 36, 24, "line")
    left = ctl.pin_area(["7:05"], "left", 36, 24, "line")
    assert all(right.getpixel((0, y)) == line for y in range(24))
    assert all(left.getpixel((35, y)) == line for y in range(24))
    assert right.getpixel((1, 0)) == (0, 0, 0) and left.getpixel((34, 0)) == (0, 0, 0)
    shade = ctl.pin_area(["7:05"], "right", 36, 24, "shade")
    assert shade.getpixel((0, 0)) == shade.getpixel((35, 23)) == (0x00, 0x11, 0x33)
    green = ctl.pin_area(["7:05"], "left", 36, 24, "shade", "#003300")
    assert green.getpixel((35, 0)) == (0x00, 0x33, 0x00)
    with pytest.raises(ValueError):
        run(make().set_pin(edge="shade", shade="nope"))
    plain = ctl.pin_area(["7:05"], "right", 36, 24, "none")
    assert plain.getpixel((0, 0)) == (0, 0, 0) and all(plain.getpixel((0, y)) == (0, 0, 0) for y in range(24))
    with pytest.raises(ValueError):
        run(make().set_pin(edge="dots"))


def test_small_pin_holds_the_widest_time_and_temperature():
    assert ctl.Pin(size="small").width(144) == 30
    for text in ("12:55\n\U0001f327\ufe0f-10\u00b0", "12:55\n\u2600\ufe0f102\u00b0"):
        assert ctl.pin_area([text], "right", 30, 24, "line").size == (30, 24)


def test_weather_graph_page_is_a_picture(monkeypatch):
    async def find_place(session, name):
        return sources.Place("Baltimore", 39.29, -76.61)

    hours = tuple(30 + abs(12 - hour) * -1.5 + 18 for hour in range(24))

    async def fetch_day_temperatures(session, place, unit):
        return sources.DayTemperatures("Baltimore", unit, hours, 9)

    monkeypatch.setattr(sources, "find_place", find_place)
    monkeypatch.setattr(sources, "fetch_day_temperatures", fetch_day_temperatures)

    async def go():
        c = make()
        await c.start_weather("Baltimore", current=False, graph=True)
        status, picture = c.status(), c.picture
        await c.close()
        return status, picture

    status, picture = run(go())
    assert status["mode"] == "weather" and "temperature graph" in status["detail"]
    assert status["text"].startswith("graph Baltimore 9 ") and not status["scrolling"]
    assert picture.size == (144, 24)
