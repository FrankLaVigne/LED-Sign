"""A small web app to control the sign from a browser.

It holds the one Bluetooth connection, so the page and the MCP server
(``mcp_server.py``) both go through its HTTP API.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import binascii
import io
import logging
from datetime import date, datetime
from pathlib import Path

from aiohttp import web

from . import emoji, render, sources
from .controller import (
    DEFAULT_CLOCK_FORMAT,
    DEFAULT_DWELL,
    DEFAULT_NEWS_DWELL,
    DEFAULT_QUOTE_DWELL,
    DEFAULT_NEWS_REFRESH,
    DEFAULT_SPEED,
    DEFAULT_STOCK_REFRESH,
    DEFAULT_WEATHER_REFRESH,
    SEND_ERRORS,
    SignController,
    Style,
    clock_text,
    countdown_text,
    parse_date,
)

LOGGER = logging.getLogger(__name__)

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000
INDEX = Path(__file__).parent / "static" / "index.html"
CONTROLLER = web.AppKey("controller", SignController)


def _fail(status: int, message: str) -> web.Response:
    return web.json_response({"error": message}, status=status)


def _style(data) -> Style:
    """Build a Style from request fields, using defaults for missing ones."""
    speed = data.get("speed", DEFAULT_SPEED)
    if isinstance(speed, str):
        try:
            speed = int(speed)
        except ValueError:
            raise ValueError("The speed must be a whole number.") from None
    return Style(
        color=str(data.get("color") or "white"),
        background=str(data.get("background") or "black"),
        layout=str(data.get("layout") or "auto"),
        speed=speed,
    ).checked()


async def _body(request: web.Request) -> dict:
    # Requiring JSON stops other websites from posting forms to this server.
    if request.content_type != "application/json":
        raise ValueError("Send the request as application/json.")
    try:
        data = await request.json()
    except ValueError:
        raise ValueError("The request body is not valid JSON.") from None
    if not isinstance(data, dict):
        raise ValueError("The request body must be a JSON object.")
    return data


async def _image_bytes(controller: SignController, data: dict) -> bytes:
    """The picture: uploaded as base64 or a data: address, or at a web address."""
    encoded = data.get("image")
    if not encoded and isinstance(data.get("url"), str) and data["url"].strip():
        return await controller.fetch_picture(data["url"])
    if not isinstance(encoded, str) or not encoded:
        raise ValueError("Choose an image, or give the web address of one.")
    if encoded.startswith("data:"):
        encoded = encoded.partition(",")[2]
    try:
        return base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("The image did not arrive whole. Try choosing it again.") from None


def _picture_response(controller: SignController, rendered) -> web.Response:
    buffer = io.BytesIO()
    rendered.image.save(buffer, format="PNG")
    width, height = controller.sign_size
    pins = []
    for area in controller.pin_pictures():
        pin_buffer = io.BytesIO()
        area.image.save(pin_buffer, format="PNG")
        pins.append(
            {
                "side": area.side,
                "width": area.width,
                "image_width": area.image.width,
                "scroll": area.scroll,
                "image": "data:image/png;base64," + base64.b64encode(pin_buffer.getvalue()).decode(),
            }
        )
    return web.json_response(
        {
            "pins": pins,
            "image": "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode(),
            "width": rendered.image.width,
            "height": rendered.image.height,
            "sign_width": width,
            "sign_height": height,
            "scroll": rendered.scroll,
        }
    )


def _seconds(data: dict, key: str, default: float) -> float:
    """Read a refresh time given in minutes; return seconds."""
    value = data.get(key)
    if value is None or value == "":
        return default
    try:
        return float(value) * 60
    except (TypeError, ValueError):
        raise ValueError("The refresh time must be a number of minutes.") from None


def _number(data: dict, key: str, default: float) -> float:
    value = data.get(key)
    if value is None or value == "":
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        raise ValueError(f"'{key}' must be a number.") from None


@web.middleware
async def errors(request: web.Request, handler):
    try:
        return await handler(request)
    except web.HTTPException:
        raise
    except ValueError as err:
        return _fail(400, str(err))
    except sources.SourceError as err:
        return _fail(502, str(err))
    except SEND_ERRORS as err:
        return _fail(503, str(err) or type(err).__name__)


async def index(_request: web.Request) -> web.FileResponse:
    return web.FileResponse(INDEX, headers={"Cache-Control": "no-cache"})


async def status(request: web.Request) -> web.Response:
    return web.json_response(request.app[CONTROLLER].status())


async def preview(request: web.Request) -> web.Response:
    controller = request.app[CONTROLLER]
    query = request.query
    if query.get("clock"):
        text = clock_text(query.get("format") or DEFAULT_CLOCK_FORMAT, datetime.now())
    elif query.get("countdown"):
        text = countdown_text(
            parse_date(query["countdown"]), query.get("label", ""), date.today()
        )
    else:
        text = query.get("text", "")
    return _picture_response(controller, controller.preview(text, _style(query)))


async def pin(request: web.Request) -> web.Response:
    """Hold the time and temperature at one end of the sign (and stocks at the other), or stop."""
    controller = request.app[CONTROLLER]
    data = await _body(request)
    if data.get("enabled", True):
        await controller.set_pin(
            str(data.get("side") or "right"),
            str(data.get("size") or "quarter"),
            str(data.get("place") or ""),
            str(data.get("unit") or "F"),
            data.get("symbols") or "",
            str(data.get("edge") or "line"),
            str(data.get("shade") or ""),
        )
    else:
        await controller.clear_pin()
    return web.json_response(controller.status())


async def image(request: web.Request) -> web.Response:
    controller = request.app[CONTROLLER]
    data = await _body(request)
    picture = await _image_bytes(controller, data)
    await controller.show_image(picture, str(data.get("fit") or "fit"), _style(data))
    return web.json_response(controller.status())


async def image_preview(request: web.Request) -> web.Response:
    """Draw an uploaded picture as it would be sent, without sending it."""
    controller = request.app[CONTROLLER]
    data = await _body(request)
    rendered = controller.preview_image(
        await _image_bytes(controller, data),
        str(data.get("fit") or "fit"),
        str(data.get("background") or "black"),
    )
    return _picture_response(controller, rendered)


async def image_current(request: web.Request) -> web.Response:
    """The uploaded picture the sign is showing now."""
    controller = request.app[CONTROLLER]
    if controller.picture is None:
        raise web.HTTPNotFound()
    return _picture_response(
        controller, render.Rendered(controller.picture, controller.scrolling, 0, ())
    )


async def screen(request: web.Request) -> web.Response:
    """What the app last sent, as a picture: the terminal app shows this."""
    controller = request.app[CONTROLLER]
    if controller.picture is not None:
        rendered = render.Rendered(controller.picture, controller.scrolling, 0, ())
    elif controller.sent_at is None:
        raise web.HTTPNotFound()
    else:
        rendered = controller.preview(controller.text, controller.style)
    return _picture_response(controller, rendered)


async def message(request: web.Request) -> web.Response:
    controller = request.app[CONTROLLER]
    data = await _body(request)
    text = data.get("text")
    if not isinstance(text, str):
        raise ValueError("Give the text to show.")
    await controller.show_message(text, _style(data))
    return web.json_response(controller.status())


async def clock(request: web.Request) -> web.Response:
    controller = request.app[CONTROLLER]
    data = await _body(request)
    fmt = data.get("format") or DEFAULT_CLOCK_FORMAT
    if not isinstance(fmt, str):
        raise ValueError("The clock format must be text.")
    await controller.start_clock(_style(data), fmt)
    return web.json_response(controller.status())


async def stocks(request: web.Request) -> web.Response:
    controller = request.app[CONTROLLER]
    data = await _body(request)
    symbols = data.get("symbols")
    if not isinstance(symbols, (str, list)):
        raise ValueError("Give the ticker symbols to show.")
    await controller.start_stocks(
        symbols, _style(data), _seconds(data, "refresh_minutes", DEFAULT_STOCK_REFRESH)
    )
    return web.json_response(controller.status())


async def weather(request: web.Request) -> web.Response:
    controller = request.app[CONTROLLER]
    data = await _body(request)
    locations = data.get("locations", data.get("location"))
    if not isinstance(locations, (str, list)):
        raise ValueError("Give a place name or postal code for the weather.")
    await controller.start_weather(
        locations,
        _style(data),
        str(data.get("unit") or "F"),
        _seconds(data, "refresh_minutes", DEFAULT_WEATHER_REFRESH),
        with_clock=bool(data.get("with_clock")),
        dwell=_number(data, "seconds", DEFAULT_DWELL),
        forecast=bool(data.get("forecast")),
        outlook=bool(data.get("outlook")),
        sun=bool(data.get("sun")),
        tides=bool(data.get("tides")),
        moon=bool(data.get("moon")),
        hourly=bool(data.get("hourly")),
        daylight=bool(data.get("daylight")),
        hourly_step=data.get("hourly_step") or 1,
        hourly_hours=data.get("hourly_hours") or sources.HOURLY_HOURS,
        alerts=bool(data.get("alerts")),
        current=bool(data.get("current", True)),
        wind=bool(data.get("wind")),
        graph=bool(data.get("graph")),
    )
    return web.json_response(controller.status())


async def news(request: web.Request) -> web.Response:
    controller = request.app[CONTROLLER]
    data = await _body(request)
    feeds = data.get("feeds")
    if not isinstance(feeds, (str, list)):
        raise ValueError("Give the news feeds to show.")
    for key in ("only", "skip"):
        if not isinstance(data.get(key) or "", (str, list)):
            raise ValueError(f"'{key}' must be words separated by commas.")
    count = data.get("count")
    await controller.start_news(
        feeds,
        _style(data),
        count=sources.DEFAULT_HEADLINES if count in (None, "") else count,
        only=data.get("only"),
        skip=data.get("skip"),
        ticker=bool(data.get("ticker")),
        two_lines=bool(data.get("two_lines")),
        screens=bool(data.get("screens")),
        show_source=data.get("show_source", True) is not False,
        dwell=_number(data, "seconds", DEFAULT_NEWS_DWELL),
        refresh=_seconds(data, "refresh_minutes", DEFAULT_NEWS_REFRESH),
    )
    return web.json_response(controller.status())


async def quote(request: web.Request) -> web.Response:
    controller = request.app[CONTROLLER]
    data = await _body(request)
    await controller.start_quote(
        _style(data),
        view=str(data.get("view") or "screens"),
        dwell=_number(data, "seconds", DEFAULT_QUOTE_DWELL),
    )
    return web.json_response(controller.status())


async def traffic(request: web.Request) -> web.Response:
    controller = request.app[CONTROLLER]
    data = await _body(request)
    for key in ("roads", "routes"):
        if not isinstance(data.get(key) or "", (str, list)):
            raise ValueError(f"'{key}' must be text or a list.")
    await controller.start_traffic(
        str(data.get("start") or sources.DEFAULT_TRAFFIC_START),
        str(data.get("end") or sources.DEFAULT_TRAFFIC_END),
        data.get("roads", sources.DEFAULT_TRAFFIC_ROADS) or "",
        data.get("routes", sources.DEFAULT_TRAFFIC_ROUTES) or "",
        _style(data),
        miles=_number(data, "miles", sources.DEFAULT_TRAFFIC_MILES),
        dwell=_number(data, "seconds", DEFAULT_DWELL),
    )
    return web.json_response(controller.status())


async def traffic_routes(request: web.Request) -> web.Response:
    """The stretches of road that have a travel time, to choose from."""
    return web.json_response({"routes": await request.app[CONTROLLER].traffic_routes()})


async def news_feeds(_request: web.Request) -> web.Response:
    """The feeds that can be asked for by name."""
    return web.json_response({"feeds": list(sources.NEWS_FEEDS)})


async def emoji_list(request: web.Request) -> web.Response:
    """Every emoji this machine can draw, grouped as on a phone keyboard."""
    data = await asyncio.to_thread(emoji.available)
    return web.json_response(data, headers={"Cache-Control": "max-age=3600"})


async def loop(request: web.Request) -> web.Response:
    controller = request.app[CONTROLLER]
    data = await _body(request)
    items = data.get("items")
    if not isinstance(items, list):
        raise ValueError("Give the pages of the loop as a list.")
    await controller.start_loop(items, _style(data), _number(data, "seconds", DEFAULT_DWELL))
    return web.json_response(controller.status())


async def worldclock(request: web.Request) -> web.Response:
    controller = request.app[CONTROLLER]
    data = await _body(request)
    places = data.get("places")
    if not isinstance(places, (str, list)):
        raise ValueError("Give the places to show the time for.")
    await controller.start_world_clock(
        places,
        _style(data),
        columns=bool(data.get("columns")),
        dwell=_number(data, "seconds", DEFAULT_DWELL),
    )
    return web.json_response(controller.status())


async def countdown(request: web.Request) -> web.Response:
    controller = request.app[CONTROLLER]
    data = await _body(request)
    target = data.get("date")
    label = data.get("label") or ""
    if not isinstance(target, str) or not isinstance(label, str):
        raise ValueError("Give the date as YYYY-MM-DD.")
    await controller.start_countdown(target, label, _style(data))
    return web.json_response(controller.status())


async def stop(request: web.Request) -> web.Response:
    controller = request.app[CONTROLLER]
    await _body(request)
    await controller.stop()
    return web.json_response(controller.status())


def create_app(controller: SignController, *, locate_on_start: bool = True) -> web.Application:
    # Room for an uploaded photo, which arrives as base64 inside JSON.
    app = web.Application(middlewares=[errors], client_max_size=render.MAX_IMAGE_BYTES * 3 // 2)
    app[CONTROLLER] = controller
    app.add_routes(
        [
            web.get("/", index),
            web.get("/api/status", status),
            web.get("/api/preview", preview),
            web.get("/api/screen", screen),
            web.get("/api/emoji", emoji_list),
            web.post("/api/message", message),
            web.post("/api/image", image),
            web.post("/api/image/preview", image_preview),
            web.get("/api/image/current", image_current),
            web.post("/api/clock", clock),
            web.post("/api/worldclock", worldclock),
            web.post("/api/stocks", stocks),
            web.post("/api/weather", weather),
            web.get("/api/news/feeds", news_feeds),
            web.post("/api/news", news),
            web.post("/api/quote", quote),
            web.post("/api/traffic", traffic),
            web.get("/api/traffic/routes", traffic_routes),
            web.post("/api/countdown", countdown),
            web.post("/api/loop", loop),
            web.post("/api/pin", pin),
            web.post("/api/stop", stop),
        ]
    )

    async def lifecycle(app: web.Application):
        async def locate() -> None:
            # Learn the sign's size early so previews match it.
            try:
                await controller.locate()
            except SEND_ERRORS as err:
                controller.error = str(err) or type(err).__name__

        task = asyncio.create_task(locate()) if locate_on_start else None
        yield
        if task:
            task.cancel()
        await controller.close()

    app.cleanup_ctx.append(lifecycle)
    return app


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="sign-web", description="Web app to control a CoolLEDUX LED sign."
    )
    parser.add_argument("--host", default=DEFAULT_HOST, help=f"address to listen on (default: {DEFAULT_HOST}; use 0.0.0.0 to allow other devices on your network)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"port to listen on (default: {DEFAULT_PORT})")
    parser.add_argument("--address", help="Bluetooth address of the sign, if more than one is in range")
    parser.add_argument("--debug", action="store_true", help="log the Bluetooth traffic")
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("bleak").setLevel(logging.WARNING)
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)
    if args.host not in ("127.0.0.1", "localhost", "::1"):
        LOGGER.warning(
            "Listening on %s: anyone who can reach this computer on the network "
            "can change the sign. There is no password.",
            args.host,
        )
    app = create_app(SignController(args.address))
    web.run_app(app, host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
