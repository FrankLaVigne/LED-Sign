import asyncio
from datetime import date, datetime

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
    assert ctl.countdown_text(date(2026, 12, 25), "Christmas", today) == "5 days until\nChristmas"
    assert ctl.countdown_text(date(2026, 12, 21), "Party", today) == "1 day until\nParty"
    assert ctl.countdown_text(today, "Party", today) == "Today:\nParty"
    assert ctl.countdown_text(date(2026, 12, 25), "", today) == "5 days to go"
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
        return sources.Forecast("Baltimore", unit, 52, 34, 63, 80, days)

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
