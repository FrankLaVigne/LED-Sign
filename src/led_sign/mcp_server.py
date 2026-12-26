"""MCP server that lets an AI agent control the sign.

It talks to the web app's HTTP API instead of to Bluetooth, because the sign
accepts one connection and the web app holds it. Start the web app first
(``uv run sign-web``), then run this over stdio (``uv run sign-mcp``).
"""

from __future__ import annotations

import base64
import os
from pathlib import Path

import aiohttp
from mcp.server.mcpserver import MCPServer

DEFAULT_URL = "http://127.0.0.1:8000"
TIMEOUT = aiohttp.ClientTimeout(total=60)

server = MCPServer(
    "led-sign",
    instructions=(
        "Controls a 144x24 pixel full-colour LED window sign. Text that fits is "
        "shown still on one or two lines; longer text scrolls left. Emoji are "
        "drawn in colour. In text, {red} or {#ff8800} changes the colour of what "
        "follows and {} changes it back; \\n starts a new line. Colours are names "
        "or #rrggbb. People nearby can see the sign, so only show what the user "
        "asked for."
    ),
)


def _base_url() -> str:
    return os.environ.get("LED_SIGN_URL", DEFAULT_URL).rstrip("/")


async def _call(method: str, path: str, body: dict | None = None) -> dict:
    url = _base_url() + path
    try:
        async with aiohttp.ClientSession(timeout=TIMEOUT) as session:
            async with session.request(method, url, json=body) as response:
                data = await response.json(content_type=None)
    except aiohttp.ClientConnectionError:
        raise RuntimeError(
            f"The sign's web app is not running at {_base_url()}. "
            "Start it with: uv run sign-web"
        ) from None
    except (aiohttp.ClientError, TimeoutError, ValueError) as err:
        raise RuntimeError(f"The sign's web app did not answer properly: {err}") from None
    if response.status >= 400:
        raise RuntimeError(data.get("error") if isinstance(data, dict) else str(data))
    return data


def _style(color: str, background: str, layout: str = "auto", speed: int = 225) -> dict:
    return {"color": color, "background": background, "layout": layout, "speed": speed}


def _summary(status: dict) -> str:
    mode = status.get("mode", "idle")
    detail = status.get("detail")
    parts = [f"Mode: {mode}" + (f" ({detail})" if detail else "")]
    if status.get("text"):
        moving = "scrolling" if status.get("scrolling") else "still"
        parts.append(f"Showing ({moving}): {status['text']!r}")
    if status.get("pages", 1) > 1:
        parts.append(f"Taking turns between {status['pages']} pages")
    sign = status.get("sign")
    parts.append(
        f"Sign: {sign['name']} {sign['width']}x{sign['height']}" if sign else "Sign: not found yet"
    )
    if status.get("error"):
        parts.append(f"Last error: {status['error']}")
    return "\n".join(parts)


@server.tool()
async def show_message(
    text: str,
    color: str = "white",
    background: str = "black",
    layout: str = "auto",
    speed: int = 225,
) -> str:
    """Show text on the sign, replacing whatever it shows now.

    layout is "auto" (still if it fits, otherwise scroll), "static",
    "scroll", or "twoline" (like auto, but scrolls as two lines of smaller
    letters). speed is the scroll speed, 0 to 255; higher is faster.
    """
    body = {"text": text, **_style(color, background, layout, speed)}
    return _summary(await _call("POST", "/api/message", body))


@server.tool()
async def show_image(path: str, fit: str = "fit", background: str = "black", speed: int = 225) -> str:
    """Show a picture file (PNG, JPEG, GIF, WebP or BMP) on the sign.

    path is a file on this computer, or an http(s) address of a picture. fit is "fit" (all of it, with bars at
    the sides), "fill" (cover the sign, cropping what sticks out), "stretch"
    or "scroll" (as tall as the sign, scrolling left if it is wider). The
    sign is 144 by 24 pixels, so wide, simple pictures work best.
    """
    if path.lower().startswith(("http://", "https://")):
        picture = {"url": path}
    else:
        try:
            data = Path(path).expanduser().read_bytes()
        except OSError as err:
            raise RuntimeError(f"Cannot read {path}: {err.strerror or err}") from None
        picture = {"image": base64.b64encode(data).decode()}
    body = {
        **picture,
        "fit": fit,
        **_style("white", background, "auto", speed),
    }
    return _summary(await _call("POST", "/api/image", body))


@server.tool()
async def show_clock(color: str = "white", background: str = "black") -> str:
    """Show the time and date, kept up to date every minute."""
    return _summary(await _call("POST", "/api/clock", _style(color, background)))


@server.tool()
async def show_stocks(
    symbols: list[str], refresh_minutes: float = 5, speed: int = 225
) -> str:
    """Show a scrolling stock ticker: price and the day's change in green or red.

    symbols are ticker symbols such as ["AAPL", "MSFT"]. Quotes are refreshed
    every refresh_minutes (at least 1).
    """
    body = {
        "symbols": symbols,
        "refresh_minutes": refresh_minutes,
        **_style("white", "black", "scroll", speed),
    }
    return _summary(await _call("POST", "/api/stocks", body))


@server.tool()
async def show_weather(
    locations: list[str],
    unit: str = "F",
    with_clock: bool = False,
    refresh_minutes: float = 15,
    forecast: bool = False,
    outlook: bool = False,
    sun: bool = False,
    tides: bool = False,
    moon: bool = False,
    hourly: bool = False,
    hourly_step: int = 1,
    daylight: bool = False,
    hourly_hours: int = 36,
    alerts: bool = False,
    current: bool = True,
    wind: bool = False,
    graph: bool = False,
) -> str:
    """Show the current weather with an icon and today's high and low.

    forecast adds a page for the next 24 hours and outlook a page for the
    next three days, after each place's current weather. sun adds sunrise
    and sunset, tides the next high and low tide (United States coasts only,
    from NOAA), and moon one page with the moon's phase. hourly adds the
    next 36 hours, four hours to a page with an icon and temperature each,
    hourly_step (1, 2 or 3) hours apart: 9, 5 or 3 pages per place. daylight adds the hours and minutes
    of daylight today and tomorrow. hourly_hours (12, 24 or 36) is how far
    ahead the hourly pages go. alerts shows each weather alert in force (United
    States only) on its own page from when it is issued until it ends.
    current=False leaves out the page with the weather now. wind adds a page
    with wind speed and direction, gusts and the wind chill. graph adds a
    page that draws today's temperature as a line from midnight to midnight.

    locations are towns or postal codes, such as ["Baltimore, Maryland",
    "90210"]. Several places are shown in turn. unit is "F" or "C".
    with_clock makes the weather take turns with the time and date.
    """
    body = {
        "locations": locations,
        "unit": unit,
        "with_clock": with_clock,
        "forecast": forecast,
        "outlook": outlook,
        "sun": sun,
        "tides": tides,
        "moon": moon,
        "hourly": hourly,
        "daylight": daylight,
        "hourly_step": hourly_step,
        "hourly_hours": hourly_hours,
        "alerts": alerts,
        "current": current,
        "wind": wind,
        "graph": graph,
        "refresh_minutes": refresh_minutes,
        **_style("white", "black"),
    }
    return _summary(await _call("POST", "/api/weather", body))


@server.tool()
async def show_news(
    feeds: list[str],
    count: int = 5,
    only: list[str] | None = None,
    skip: list[str] | None = None,
    ticker: bool = False,
    two_lines: bool = False,
    screens: bool = False,
    show_source: bool = True,
    seconds: float = 20,
    refresh_minutes: float = 10,
    speed: int = 225,
) -> str:
    """Show the newest headlines from RSS or Atom news feeds.

    feeds are web addresses of feeds, or these names: BBC, BBC World,
    BBC Tech, NPR, NYT, CNBC, ESPN, Hacker News, Ars Technica, The Verge,
    TechCrunch. count is how many headlines (1 to 12), shared between the
    feeds. only keeps headlines that mention any of those words; skip drops
    headlines that mention any of them.

    Each headline gets the sign for `seconds` in turn; with ticker they all
    scroll past on one line instead. two_lines splits each headline over
    two lines of smaller letters, so a long one gets past in less time; it
    scrolls. screens shows nothing moving: each headline fills the sign with
    two still lines, a long one continuing on the next screen, and `seconds`
    is then the time per screen (about 6 reads well). Use at most one of
    ticker, two_lines and screens. show_source puts the feed's name in
    front of each headline.
    """
    body = {
        "feeds": feeds,
        "count": count,
        "only": only or [],
        "skip": skip or [],
        "ticker": ticker,
        "two_lines": two_lines,
        "screens": screens,
        "show_source": show_source,
        "seconds": seconds,
        "refresh_minutes": refresh_minutes,
        **_style("white", "black", "auto", speed),
    }
    return _summary(await _call("POST", "/api/news", body))


@server.tool()
async def show_quote(view: str = "screens", seconds: float = 8, color: str = "white") -> str:
    """Show the quote of the day and who said it; it changes each day.

    view is "screens" (nothing moves: two lines fill the sign and a long
    quote continues on the next screen, each staying `seconds`), "twoline"
    (two lines that scroll together if the quote does not fit) or "scroll"
    (one line).
    """
    body = {"view": view, "seconds": seconds, **_style(color, "black")}
    return _summary(await _call("POST", "/api/quote", body))


@server.tool()
async def show_traffic(
    start: str = "21771",
    end: str = "Gaithersburg, MD",
    roads: str = "I-270; I-70; MD 27",
    routes: str = "I-270 South, I-70 to I-370",
    miles: float = 15,
    seconds: float = 15,
) -> str:
    """Show Maryland traffic for a trip, from the state's public feeds.

    routes are stretches of road the state times (names as the state lists
    them, separated by semicolons); each gets a page with minutes and speed.
    roads are watched for incidents in the area between start and end,
    widened by `miles`; each incident gets a page, and with none one page
    says so. Roads are drawn with their route markers. Maryland only.
    """
    body = {
        "start": start, "end": end, "roads": roads, "routes": routes,
        "miles": miles, "seconds": seconds, **_style("white", "black"),
    }
    return _summary(await _call("POST", "/api/traffic", body))


@server.tool()
async def show_world_clock(
    places: list[str], speed: int = 225, columns: bool = False, seconds: float = 15
) -> str:
    """Show the current time in several places, updated every minute.

    By default the times scroll past on one line. With columns they stand
    still, three places side by side, and when there are more than three the
    pages take turns, each staying `seconds`. To choose who shares a page,
    give one string per page, such as ["DC", "UTC; London; Tokyo"]; a place
    alone on its page is shown large with its date.

    places are city names, postal codes or zone names such as
    ["DC", "London", "Asia/Tokyo"].
    """
    body = {
        "places": places,
        "columns": columns,
        "seconds": seconds,
        **_style("white", "black", "scroll", speed),
    }
    return _summary(await _call("POST", "/api/worldclock", body))


@server.tool()
async def show_countdown(
    date: str, label: str = "", color: str = "white", background: str = "black"
) -> str:
    """Show how many days are left until a date, updated each day.

    date is YYYY-MM-DD and must not be in the past. label names the event,
    for example "Christmas".
    """
    body = {"date": date, "label": label, **_style(color, background)}
    return _summary(await _call("POST", "/api/countdown", body))


@server.tool()
async def show_loop(items: list[dict], seconds: float = 15) -> str:
    """Take turns between several pages, each staying `seconds` (at least 5).

    Each item is an object with a "type" and that type's fields:
    {"type": "message", "text": "...", "color": "white"},
    {"type": "clock"},
    {"type": "weather", "place": "Baltimore", "unit": "F", "view": "now"}
      (view is "now", "next24" for the next 24 hours, "outlook" for 3 days,
      "sun" for sunrise and sunset, "daylight" for the hours of daylight
      today and tomorrow, or "tides" for United States coasts),
    {"type": "moon"},
    {"type": "quote"} (the quote of the day),
    {"type": "countdown", "date": "YYYY-MM-DD", "label": "..."},
    {"type": "stocks", "symbols": "AAPL, MSFT"},
    {"type": "news", "feeds": "BBC, NPR", "count": 3, "only": "", "skip": ""},
    {"type": "worldclock", "places": "UTC; London"}.
    An item may carry its own "seconds".
    """
    body = {"items": items, "seconds": seconds, **_style("white", "black")}
    return _summary(await _call("POST", "/api/loop", body))


@server.tool()
async def pin_time(
    side: str = "right",
    size: str = "quarter",
    place: str = "",
    unit: str = "F",
    symbols: str = "",
    edge: str = "line",
    shade: str = "",
) -> str:
    """Hold the time, and the temperature at a place, at one end of the sign.

    Everything shown afterwards uses the rest of the sign and scrolls past the
    pinned part. ``side`` is "left" or "right"; ``size`` is "small"
    (the narrowest that stays readable), or "quarter" or "third" of the
    sign's width. ``place`` is a town or postal code for the
    temperature; leave it empty to pin only the time. ``symbols`` (for
    example "AAPL, MSFT") adds an area of the same size at the other end
    showing those stocks one at a time, standing still. ``edge`` sets the
    pinned part apart: "line" (a dim line beside it), "shade" (a background
    of the colour ``shade``, such as "#001133" or "navy"; dark blue when
    empty) or "none". Use ``unpin_time`` to give the whole sign
    back.
    """
    body = {
        "enabled": True, "side": side, "size": size, "place": place, "unit": unit,
        "symbols": symbols, "edge": edge, "shade": shade,
    }
    return _summary(await _call("POST", "/api/pin", body))


@server.tool()
async def unpin_time() -> str:
    """Stop holding the time and temperature at one end of the sign."""
    return _summary(await _call("POST", "/api/pin", {"enabled": False}))


@server.tool()
async def stop_updates() -> str:
    """Stop the clock, world clock, ticker, weather, news, quote or countdown from updating.

    The sign keeps showing its last picture; this does not blank it.
    """
    return _summary(await _call("POST", "/api/stop", {}))


@server.tool()
async def get_status() -> str:
    """Report what the sign is showing and whether it has been found."""
    return _summary(await _call("GET", "/api/status"))


def main() -> None:
    server.run("stdio")


if __name__ == "__main__":
    main()
