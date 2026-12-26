"""One place that owns the sign: what it shows and the Bluetooth connection.

The web app and the command line both drive a :class:`SignController`. It
keeps a single connection (the sign accepts only one), sends one picture at
a time, and runs at most one background mode: the clock, the stock ticker or
the weather.
"""

from __future__ import annotations

import asyncio
import logging
import random
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timezone
from typing import Awaitable, Callable
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import aiohttp
from bleak.exc import BleakError
from PIL import Image, ImageColor

from . import ble, protocol, render, sources

LOGGER = logging.getLogger(__name__)

DEFAULT_SPEED = 225
DEFAULT_SIZE = (144, 24)
# Time on the first line, date on the second, for example "7:05 PM" and
# "Sun Dec 20". {hour} and {day} are filled in without a leading zero.
DEFAULT_CLOCK_FORMAT = "{hour}:%M %p\\n%a %b {day}"
MAX_TEXT_LENGTH = 500

IDLE_DISCONNECT = 25.0  # seconds; frees the sign for the phone app
DEFAULT_DWELL = 15.0  # seconds each page stays up when a mode has several
MIN_DWELL = 5.0
# The sign refuses a program it has been sent before, so each transfer is made
# unique. This many different versions of one picture are tried.
SEND_ATTEMPTS = 4
RETRY_DELAY = 30.0
MIN_REFRESH = 60.0
DEFAULT_STOCK_REFRESH = 300.0
DEFAULT_WEATHER_REFRESH = 900.0
DEFAULT_NEWS_REFRESH = 600.0
QUOTE_REFRESH = 3600.0  # the quote changes once a day
QUOTE_VIEWS = ("screens", "twoline", "scroll")
DEFAULT_QUOTE_DWELL = 8.0
DEFAULT_NEWS_DWELL = 20.0  # a headline usually scrolls, so it needs longer than a still page

STILL_MODES = ("message", "image")  # sent once; nothing to keep up to date
MODES = ("idle", "message", "image", "clock", "worldclock", "stocks", "weather", "news", "quote", "traffic", "countdown", "loop")
DEFAULT_TRAFFIC_REFRESH = 120.0
MAX_LOOP_ITEMS = 12
CLOCK_COLUMNS = 3  # places side by side on one world clock page
WEATHER_VIEWS = ("now", "wind", "next24", "outlook", "sun", "daylight", "tides")
MAX_DWELL = 3600.0
MAX_LABEL_LENGTH = 60

PIN_SIDES = ("left", "right")
PIN_SIZES = {"small": 0, "quarter": 4, "third": 3}  # the pinned area is the sign's width over this
PIN_SMALL = 30  # columns for "small": the least that holds "12:55" over an emoji and "102°"
PIN_GAP = 2  # columns between the pinned text and the rest
PIN_EDGES = ("line", "shade", "none")  # how a pinned area is set apart
PIN_LINE = "#777777"  # a dim line on the column next to the content
PIN_SHADE = "#001133"  # a dark blue behind the pinned text
PIN_WEATHER_REFRESH = 900.0
ALERT_REFRESH = 120.0  # how often to look for new weather alerts

SEND_ERRORS = (ble.SignError, ble.SignNotFound, BleakError, TimeoutError, OSError)


@dataclass(frozen=True)
class Style:
    """How text is drawn and moved."""

    color: str = "white"
    background: str = "black"
    layout: str = "auto"
    speed: int = DEFAULT_SPEED
    font_path: str | None = None

    def checked(self) -> Style:
        """Return self, or raise ValueError naming what is wrong."""
        for value in (self.color, self.background):
            try:
                ImageColor.getrgb(value)
            except (ValueError, AttributeError, TypeError):
                raise ValueError(f"Unknown colour: {value}") from None
        if self.layout not in render.LAYOUTS:
            raise ValueError(f"The layout must be one of {', '.join(render.LAYOUTS)}.")
        if isinstance(self.speed, bool) or not isinstance(self.speed, int):
            raise ValueError("The speed must be a whole number.")
        if not 0 <= self.speed <= 255:
            raise ValueError("The speed must be between 0 and 255.")
        return self


@dataclass(frozen=True)
class Page:
    """One picture in a live mode, with optional overrides of the mode's style."""

    text: str
    color: str | None = None
    layout: str | None = None
    seconds: float | None = None  # how long it stays when pages take turns
    # Makes the picture from the area's width and height, in place of drawing
    # the text; the text then only says when the picture has changed.
    draw: Callable[[int, int], render.Rendered] | None = field(default=None, compare=False)

    def styled(self, style: Style) -> Style:
        changes = {}
        if self.color:
            changes["color"] = self.color
        if self.layout:
            changes["layout"] = self.layout
        return replace(style, **changes) if changes else style


@dataclass(frozen=True)
class Pin:
    """The time, and the temperature at ``place`` if given, held at one end of the sign.

    With ``symbols``, an area of the same size at the other end shows those
    stocks, one at a time and standing still. Everything else goes in between.
    """

    side: str = "right"
    size: str = "quarter"
    place: sources.Place | None = None
    unit: str = "F"
    symbols: tuple[str, ...] = ()
    edge: str = "line"
    shade: str = PIN_SHADE  # the background when the edge is "shade"

    def width(self, sign_width: int) -> int:
        """The width of one pinned area."""
        if self.size == "small":
            return min(PIN_SMALL, sign_width // 3)
        return sign_width // PIN_SIZES[self.size]

    def taken(self, sign_width: int) -> int:
        """The width of everything pinned."""
        return self.width(sign_width) * (2 if self.symbols else 1)

    @property
    def other_side(self) -> str:
        return "left" if self.side == "right" else "right"


@dataclass(frozen=True)
class Pinned:
    """One pinned area: its picture, its side, and whether the picture scrolls in it."""

    image: Image.Image
    side: str
    width: int  # of the area; a scrolling picture is wider
    scroll: bool = False


def pin_text(now: datetime, weather: sources.Weather | None = None) -> str:
    """For example "7:05" over a weather emoji and "45°"."""
    text = f"{now.hour % 12 or 12}:{now.minute:02d}"
    if weather is None:
        return text
    emoji = sources.describe_weather(weather.code, weather.is_day)[1]
    return f"{text}\n{emoji}{{{sources.WARM}}}{round(weather.temperature)}\u00b0{{}}"


def pin_area(
    texts: list[str], side: str, width: int, height: int, edge: str, shade: str = PIN_SHADE
) -> Image.Image:
    """Draw the first of ``texts`` that fits in a pinned area at ``side`` of the sign.

    ``edge`` sets the area apart from the content beside it: a dim line on
    the column nearest the content, a dark shade behind the text, or nothing.
    """
    background = shade if edge == "shade" else "black"
    area = Image.new("RGB", (width, height), background)
    if edge == "shade":
        left = PIN_GAP // 2
    else:
        left = PIN_GAP if side == "right" else 0
    failure: ValueError | None = None
    for text in texts:
        try:
            drawn = render.render_text(
                text, width - PIN_GAP, height, background=background, layout="static"
            ).image
        except ValueError as error:
            failure = error
            continue
        area.paste(drawn, (left, 0))
        failure = None
        break
    if failure and len(texts) == 1:
        raise failure
    if edge == "line":
        column = 0 if side == "right" else width - 1
        area.paste(PIN_LINE, (column, 0, column + 1, height))
    return area


def stock_tile(
    quote: sources.Quote, width: int, height: int, side: str = "left", edge: str = "none",
    shade: str = PIN_SHADE,
) -> Image.Image:
    """One stock, standing still: its symbol in colour over the day's change in percent."""
    return pin_area(sources.stock_tile_texts(quote), side, width, height, edge, shade)


def as_page(item: str | Page) -> Page:
    return item if isinstance(item, Page) else Page(item)


def with_line_breaks(text: str) -> str:
    """Turn the two characters backslash-n into a real line break."""
    return text.replace("\\n", "\n")


def clock_text(fmt: str, now: datetime) -> str:
    """The time and date; on a holiday, with its emoji in front of the date line."""
    filled = fmt.replace("{hour}", str(now.hour % 12 or 12)).replace("{day}", str(now.day))
    text = now.strftime(with_line_breaks(filled))
    emoji = sources.holiday_emoji(now.date())
    if not emoji or emoji in text:
        return text
    *above, last = text.split("\n")
    return "\n".join([*above, f"{emoji} {last}"])


def _with_holiday(text: str, day: date) -> str:
    """Put the emoji of the holiday on ``day``, if there is one, at the left."""
    emoji = sources.holiday_emoji(day)
    if not emoji or emoji in text or text.startswith("{icon:"):
        return text
    return f"{{icon:{emoji}}}{text}"


def countdown_text(target: date, label: str, today: date) -> str:
    """For example "12 days until" over "Christmas".

    A countdown to a holiday gets that holiday's emoji at the left.
    """
    return _with_holiday(_countdown_words(target, label, today), target)


def _countdown_words(target: date, label: str, today: date) -> str:
    label = " ".join(label.split())
    days = (target - today).days
    if days > 1:
        first = f"{days:,} days until"
    elif days == 1:
        first = "1 day until"
    elif days == 0:
        return f"Today:\n{label}" if label else "Today!"
    else:
        ago = f"{-days:,} day{'s' if days != -1 else ''} since"
        return f"{ago}\n{label}" if label else f"{-days:,} day{'s' if days != -1 else ''} ago"
    return f"{first}\n{label}" if label else first.removesuffix(" until") + " to go"


def parse_date(value: str) -> date:
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError:
        raise ValueError("Give the date as YYYY-MM-DD.") from None


def build_transfer(
    rendered: render.Rendered,
    info: protocol.SignInfo,
    speed: int,
    nonce: int = 0,
    pinned: list[Pinned] | None = None,
) -> protocol.Transfer:
    """Build the packets for one picture.

    ``pinned`` is the areas held at the ends of the sign. The sign then shows
    several areas at once: ``rendered`` in the rest of its width, scrolling or
    not, and each pinned picture in its own area, scrolling there or not.

    ``nonce`` changes bytes the sign does not act on, so that the same
    picture can be sent again: the sign refuses a program whose checksum it
    has seen before. A still picture carries it in the unused speed byte. A
    scrolling one gets a few extra blank columns at its end.
    """
    image = rendered.image
    pinned = pinned or []
    width = info.width - sum(area.width for area in pinned)
    column = sum(area.width for area in pinned if area.side == "left")
    if rendered.scroll:
        extra = nonce % 32
        if extra:
            wider = Image.new("RGB", (image.width + extra, image.height), image.getpixel((0, 0)))
            wider.paste(image, (0, 0))
            image = wider
        content = protocol.picture_content(
            render.to_rgb444(image),
            width,
            info.height,
            mode=protocol.MODE_SCROLL_LEFT,
            speed=speed,
            column=column,
        )
    else:
        content = protocol.picture_content(
            render.to_rgb444(image),
            width,
            info.height,
            mode=protocol.MODE_STATIC,
            speed=nonce % 256,
            column=column,
        )
    stills = [
        protocol.picture_content(
            render.to_rgb444(area.image),
            area.width,
            info.height,
            mode=protocol.MODE_SCROLL_LEFT if area.scroll else protocol.MODE_STATIC,
            speed=speed if area.scroll else nonce % 256,
            column=0 if area.side == "left" else info.width - area.width,
        )
        for area in pinned
    ]
    return protocol.program_transfer([content, *stills])


class SignController:
    def __init__(
        self,
        address: str | None = None,
        *,
        find_sign: Callable[..., Awaitable] = ble.find_sign,
        make_sign: Callable[..., ble.Sign] = ble.Sign,
        idle_disconnect: float = IDLE_DISCONNECT,
    ) -> None:
        self._address = address
        self._find_sign = find_sign
        self._make_sign = make_sign
        self._idle_disconnect = idle_disconnect
        self._lock = asyncio.Lock()  # one Bluetooth operation at a time
        # One mode change at a time. Without this, two overlapping requests
        # could each start a background task and only the later one could
        # ever be stopped.
        self._mode_lock = asyncio.Lock()
        self._device = None
        self._sign: ble.Sign | None = None
        self._idle_task: asyncio.Task | None = None
        self._mode_task: asyncio.Task | None = None
        self._session: aiohttp.ClientSession | None = None
        self._nonce = random.randrange(256)

        self.info: protocol.SignInfo | None = None
        self.mode = "idle"
        self.detail = ""  # what the mode is showing, e.g. the ticker symbols
        self.text = ""  # the text last sent, with colour markers
        self.picture: Image.Image | None = None  # the uploaded image on show, if any
        self.pages = 1  # how many pictures the mode is flipping between
        self.style = Style()
        self.scrolling = False
        self.error = ""
        self.sent_at: datetime | None = None

        self.pin: Pin | None = None
        self._pin_weather: sources.Weather | None = None
        self._pin_task: asyncio.Task | None = None
        self._pin_quotes: list[sources.Quote] = []
        self._pin_turn = 0  # which stock is on show; the next one goes out with each picture
        self._pin_shown = ""  # the pinned time and temperature in the picture last sent
        self._pin_live = False  # whether the pinned area is being kept up to date
        self._last: tuple | None = None  # what _send was last given, to send again

    # --- status and preview ---------------------------------------------

    @property
    def sign_size(self) -> tuple[int, int]:
        return (self.info.width, self.info.height) if self.info else DEFAULT_SIZE

    @property
    def size(self) -> tuple[int, int]:
        """The area that messages and pages are drawn in: the sign less any pinned area."""
        width, height = self.sign_size
        return (width - self.pin.taken(width), height) if self.pin else (width, height)

    def _pin_text(self, now: datetime | None = None) -> str:
        return pin_text(now or datetime.now(), self._pin_weather) if self.pin else ""

    def pin_pictures(self, now: datetime | None = None) -> list[Pinned]:
        """The pinned areas as they would be sent now."""
        if not self.pin:
            return []
        sign_width, height = self.sign_size
        width = self.pin.width(sign_width)
        edge = self.pin.edge
        shade = self.pin.shade
        image = pin_area([self._pin_text(now)], self.pin.side, width, height, edge, shade)
        areas = [Pinned(image, self.pin.side, width)]
        if self._pin_quotes:
            quote = self._pin_quotes[self._pin_turn % len(self._pin_quotes)]
            areas.append(Pinned(
                stock_tile(quote, width, height, self.pin.other_side, edge, shade),
                self.pin.other_side, width,
            ))
        return areas

    def status(self) -> dict:
        return {
            "sign": (
                {
                    "name": self.info.name,
                    "width": self.info.width,
                    "height": self.info.height,
                    "firmware": self.info.firmware,
                }
                if self.info
                else None
            ),
            "connected": bool(self._sign and self._sign.is_connected),
            "mode": self.mode,
            "detail": self.detail,
            "text": self.text,
            "pages": self.pages,
            "style": {
                "color": self.style.color,
                "background": self.style.background,
                "layout": self.style.layout,
                "speed": self.style.speed,
            },
            "scrolling": self.scrolling,
            "error": self.error,
            "sent_at": self.sent_at.isoformat(timespec="seconds") if self.sent_at else None,
            "pin": (
                {
                    "side": self.pin.side,
                    "size": self.pin.size,
                    "place": (self.pin.place.label or self.pin.place.name) if self.pin.place else "",
                    "unit": self.pin.unit,
                    "symbols": ", ".join(self.pin.symbols),
                    "edge": self.pin.edge,
                    "shade": self.pin.shade,
                }
                if self.pin
                else None
            ),
        }

    def preview(self, text: str, style: Style) -> render.Rendered:
        """Draw text exactly as it would be sent, without sending it."""
        width, height = self.size
        return self._render(text, style.checked(), width, height)

    @staticmethod
    def _render(text: str, style: Style, width: int, height: int) -> render.Rendered:
        if len(text) > MAX_TEXT_LENGTH:
            raise ValueError(f"The text is longer than {MAX_TEXT_LENGTH} characters.")
        return render.render_text(
            with_line_breaks(text),
            width,
            height,
            color=style.color,
            background=style.background,
            font_path=style.font_path,
            layout=style.layout,
        )

    # --- connection ------------------------------------------------------

    async def locate(self) -> protocol.SignInfo:
        """Find the sign without connecting, to learn its size."""
        async with self._lock:
            await self._locate()
        return self.info

    async def _locate(self) -> None:
        device, info = await self._find_sign(self._address)
        if not info.is_ux:
            raise ble.SignError(
                f"Found a {info.name} sign, but only the CoolLEDUX family is supported."
            )
        self._device, self.info = device, info

    async def _connected_sign(self) -> ble.Sign:
        if self._sign and self._sign.is_connected:
            return self._sign
        await self._drop()
        if self._device is None:
            await self._locate()
        try:
            sign = self._make_sign(self._device, self.info)
            await sign.connect()
        except SEND_ERRORS:
            # The remembered device may be stale. Look for the sign again.
            await self._locate()
            sign = self._make_sign(self._device, self.info)
            await sign.connect()
        self._sign = sign
        return sign

    async def _drop(self) -> None:
        sign, self._sign = self._sign, None
        if sign is not None:
            try:
                await sign.disconnect()
            except SEND_ERRORS as err:
                LOGGER.debug("disconnect failed: %s", err)

    def _schedule_idle_disconnect(self) -> None:
        if self._idle_task:
            self._idle_task.cancel()

        async def later() -> None:
            await asyncio.sleep(self._idle_disconnect)
            async with self._lock:
                await self._drop()

        self._idle_task = asyncio.create_task(later())

    async def _send(
        self,
        text: str,
        style: Style,
        draw: Callable[[int, int], render.Rendered] | None = None,
    ) -> render.Rendered:
        """Render and send. Raises ValueError for bad text, SEND_ERRORS otherwise.

        ``draw`` makes the picture from the sign's width and height instead of
        rendering ``text``; an uploaded image uses it.
        """
        async with self._lock:
            if self._idle_task:
                self._idle_task.cancel()
            try:
                sign = await self._connected_sign()
                width, height = self.size
                shown = self._pin_text()
                self._pin_turn += 1
                pinned = self.pin_pictures()
                if draw:
                    rendered = draw(width, height)
                else:
                    rendered = self._render(text, style, width, height)
                for attempt in range(SEND_ATTEMPTS):
                    self._nonce = (self._nonce + 1) % 256
                    try:
                        await sign.send(
                            build_transfer(rendered, sign.info, style.speed, self._nonce, pinned)
                        )
                        break
                    except ble.TransferRefused:
                        if attempt == SEND_ATTEMPTS - 1:
                            raise
            except SEND_ERRORS as err:
                await self._drop()
                self.error = str(err) or type(err).__name__
                raise
            except asyncio.CancelledError:
                # Stopped part-way: still let go of the sign once it has been idle.
                self._schedule_idle_disconnect()
                raise
            self.text, self.style = text, style
            self._last = (text, style, draw)
            self._pin_shown, self._pin_live = shown, True
            self.picture = rendered.image if draw else None
            self.scrolling = rendered.scroll
            self.error = ""
            self.sent_at = datetime.now()
            self._schedule_idle_disconnect()
            return rendered

    # --- modes -----------------------------------------------------------

    async def _stop_mode(self) -> None:
        task, self._mode_task = self._mode_task, None
        if task and task is not asyncio.current_task():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    def _http(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
        return self._session

    async def show_message(self, text: str, style: Style = Style()) -> render.Rendered:
        style = style.checked()
        self.preview(text, style)  # reject bad text before touching the sign
        async with self._mode_lock:
            await self._stop_mode()
            rendered = await self._send(text, style)
            self.mode, self.detail, self.pages = "message", "", 1
            return rendered

    async def show_image(
        self, data: bytes, fit: str = "fit", style: Style = Style()
    ) -> render.Rendered:
        """Show an uploaded picture: scaled to fit, to fill, stretched or scrolling."""
        style = style.checked()
        source = render.open_image(data)
        width, height = self.size
        render.render_image(source, width, height, fit, style.background)  # reject early

        def draw(sign_width: int, sign_height: int) -> render.Rendered:
            return render.render_image(source, sign_width, sign_height, fit, style.background)

        async with self._mode_lock:
            await self._stop_mode()
            rendered = await self._send("", style, draw)
            self.mode, self.detail, self.pages = "image", fit, 1
            return rendered

    async def fetch_picture(self, url: str) -> bytes:
        return await sources.fetch_picture(self._http(), url, render.MAX_IMAGE_BYTES)

    def preview_image(self, data: bytes, fit: str, background: str = "black") -> render.Rendered:
        width, height = self.size
        Style(background=background).checked()
        return render.render_image(render.open_image(data), width, height, fit, background)

    async def set_pin(
        self,
        side: str = "right",
        size: str = "quarter",
        place: str = "",
        unit: str = "F",
        symbols: str | list[str] = "",
        edge: str = "line",
        shade: str = PIN_SHADE,
    ) -> None:
        """Hold the time, and the temperature at ``place`` if given, at one end of the sign.

        With ``symbols``, those stocks are shown in an area of the same size
        at the other end, one at a time: the next stock goes out with each
        picture sent, so at least once a minute. Everything else is then drawn in the rest of the sign.
        What is on show is sent again with the pinned areas, which are redrawn
        each minute. ``edge`` sets the pinned areas apart: "line" draws a dim
        line beside them, "shade" gives them a background of the colour ``shade``
        (dark blue unless given), "none" neither.
        """
        shade = str(shade or PIN_SHADE)
        try:
            ImageColor.getrgb(shade)
        except ValueError:
            raise ValueError(f"'{shade}' is not a colour.") from None
        if edge not in PIN_EDGES:
            raise ValueError(f"The pinned edge must be one of {', '.join(PIN_EDGES)}.")
        if side not in PIN_SIDES:
            raise ValueError("Pin to the left or the right.")
        if size not in PIN_SIZES:
            raise ValueError(f"The pinned size must be one of {', '.join(PIN_SIZES)}.")
        unit = str(unit or "F").upper()
        found = weather = None
        if place and place.strip():
            found = await sources.find_place(self._http(), place.strip())
            weather = await sources.fetch_weather(self._http(), found, unit)
        wanted: list[str] = []
        quotes: list[sources.Quote] = []
        if symbols and (not isinstance(symbols, str) or symbols.strip()):
            wanted = sources.parse_symbols(symbols)
            quotes = await self._pin_stocks(wanted)
        async with self._mode_lock:
            self.pin = Pin(side, size, found, unit, tuple(wanted), edge, shade)
            self._pin_weather, self._pin_quotes = weather, quotes
            self.pin_pictures()  # reject what cannot be drawn
            if self._pin_task is None:
                self._pin_task = asyncio.create_task(self._keep_pin_fresh())
            await self._send_again()

    async def _pin_stocks(self, symbols: list[str]) -> list[sources.Quote]:
        quotes, failed = await sources.fetch_quotes(self._http(), symbols)
        if not quotes:
            raise sources.SourceError(f"Could not get a price for {', '.join(failed)}.")
        return quotes

    async def clear_pin(self) -> None:
        async with self._mode_lock:
            if self._pin_task:
                self._pin_task.cancel()
                self._pin_task = None
            had, self.pin, self._pin_weather, self._pin_quotes = self.pin, None, None, []
            if had:
                await self._send_again()

    async def _send_again(self) -> None:
        """Re-send what is on show, if this app put it there and is keeping it up."""
        if self._last and self._pin_live:
            await self._send(*self._last)

    async def _keep_pin_fresh(self) -> None:
        """Background task: redraw the pinned area when its text changes."""
        clock = asyncio.get_running_loop().time
        weather_at = clock() + PIN_WEATHER_REFRESH
        stocks_at = clock() + DEFAULT_STOCK_REFRESH
        while True:
            await asyncio.sleep(self._until_next_minute())
            pin = self.pin
            if pin is None:
                continue
            try:
                if pin.place and clock() >= weather_at:
                    weather_at = clock() + PIN_WEATHER_REFRESH
                    weather = await sources.fetch_weather(self._http(), pin.place, pin.unit)
                    if self.pin is pin:
                        self._pin_weather = weather
                if pin.symbols and clock() >= stocks_at:
                    stocks_at = clock() + DEFAULT_STOCK_REFRESH
                    quotes = await self._pin_stocks(list(pin.symbols))
                    if self.pin is pin:
                        self._pin_quotes = quotes
                if not (self._pin_live and self._last and self.pin is pin):
                    continue
                if self._pin_text() != self._pin_shown:
                    await self._send(*self._last)
            except (ValueError, sources.SourceError, *SEND_ERRORS) as err:
                LOGGER.warning("pinned area update failed: %s", str(err) or type(err).__name__)

    async def stop(self) -> None:
        """Stop updating. The sign keeps showing whatever it has."""
        async with self._mode_lock:
            self._pin_live = False
            await self._stop_mode()
            if self.mode not in STILL_MODES:
                self.mode, self.detail, self.pages = "idle", "", 1

    async def _run_mode(
        self,
        mode: str,
        detail: str,
        style: Style,
        make_pages: Callable[[], Awaitable[list[str | Page]]],
        wait: Callable[[], float],
        dwell: float = DEFAULT_DWELL,
    ) -> None:
        """Show make_pages() now, then keep it fresh in the background.

        With one page, it is sent again only when its text changes. With
        several, the sign is sent the next page when the current one has had
        its turn (``dwell`` seconds unless the page says otherwise).
        ``wait()`` says how long until the pages should be made again. The
        first send happens here so that the caller sees its errors.
        """
        style = style.checked()
        dwell = min(MAX_DWELL, max(MIN_DWELL, float(dwell)))
        async with self._mode_lock:
            await self._stop_mode()
            if self.mode not in STILL_MODES:
                self.mode, self.detail, self.pages = "idle", "", 1
            pages = [as_page(page) for page in await make_pages()]
            await self._send(pages[0].text, pages[0].styled(style), pages[0].draw)
            self.mode, self.detail, self.pages = mode, detail, len(pages)
            self._mode_task = asyncio.create_task(
                self._keep_fresh(mode, style, pages, make_pages, wait, dwell)
            )

    async def _keep_fresh(
        self,
        mode: str,
        style: Style,
        pages: list[Page],
        make_pages: Callable[[], Awaitable[list[str | Page]]],
        wait: Callable[[], float],
        dwell: float,
    ) -> None:
        """Background task of a live mode: re-send pages as they change or turn."""
        index = 0
        clock = asyncio.get_running_loop().time
        refresh_at = clock() + wait()
        turn_at = clock() + (pages[0].seconds or dwell)
        while True:
            if len(pages) > 1:
                await asyncio.sleep(max(0.0, min(refresh_at, turn_at) - clock()))
            else:
                await asyncio.sleep(max(0.0, refresh_at - clock()))
            try:
                shown = pages[index % len(pages)]
                if clock() >= refresh_at:
                    pages = [as_page(page) for page in await make_pages()]
                    self.pages = len(pages)
                    refresh_at = clock() + wait()
                    index %= len(pages)
                    if pages[index] != shown and (len(pages) == 1 or clock() < turn_at):
                        # The page on show changed (the clock ticked, say).
                        await self._send(pages[index].text, pages[index].styled(style), pages[index].draw)
                if len(pages) > 1 and clock() >= turn_at:
                    index = (index + 1) % len(pages)
                    await self._send(pages[index].text, pages[index].styled(style), pages[index].draw)
                    turn_at = clock() + min(MAX_DWELL, max(MIN_DWELL, pages[index].seconds or dwell))
                self.error = ""
            except (ValueError, sources.SourceError, *SEND_ERRORS) as err:
                self.error = str(err) or type(err).__name__
                LOGGER.warning("%s update failed: %s", mode, self.error)
                await asyncio.sleep(RETRY_DELAY)
                turn_at = clock()

    @staticmethod
    def _until_next_minute() -> float:
        return 60 - datetime.now().second + 0.2

    async def start_clock(
        self, style: Style = Style(), fmt: str = DEFAULT_CLOCK_FORMAT
    ) -> None:
        clock_text(fmt, datetime.now())  # reject a bad format early

        async def make_pages() -> list[str]:
            return [clock_text(fmt, datetime.now())]

        if style.layout == "auto":
            style = replace(style, layout="static")
        await self._run_mode("clock", "", style, make_pages, self._until_next_minute)

    async def start_world_clock(
        self,
        places: str | list[str],
        style: Style = Style(),
        *,
        columns: bool = False,
        dwell: float = DEFAULT_DWELL,
    ) -> None:
        """Show the time in several places.

        They scroll past on one line, or with ``columns`` stand still, up to
        three to a page, with the pages taking turns. Each line of ``places``
        is then one page, and a place on a line by itself also gets its date.
        """
        groups = sources.parse_place_groups(places, CLOCK_COLUMNS)
        pages = [
            [await sources.find_clock_place(self._http(), place) for place in group]
            for group in groups
        ]
        found = [place for page in pages for place in page]
        detail = ", ".join(place.label for place in found)
        if columns:
            pages = [
                [self._fit_clock_place(place, len(page)) for place in page] if len(page) > 1 else page
                for page in pages
            ]

        async def make_pages() -> list[str]:
            now = datetime.now(timezone.utc)
            if columns:
                return sources.world_clock_columns(pages, now)
            return [sources.world_clock_text(found, now)]

        await self._run_mode(
            "worldclock",
            detail,
            replace(style, layout="auto" if columns else "scroll"),
            make_pages,
            self._until_next_minute,
            dwell,
        )

    def _fit_clock_place(self, place: sources.ClockPlace, columns: int) -> sources.ClockPlace:
        """Shorten the place's name until it fits its column of the world clock."""
        width, height = self.size
        for name in sources.short_place_names(place.label):
            try:
                # "12:00 AM" is as wide as a time gets.
                render.render_text(
                    f"{name}\n12:00 AM",
                    width // columns - render.COLUMN_GAP,
                    height,
                    layout="static",
                )
            except render.TextDoesNotFit:
                continue
            return replace(place, label=name)
        return place

    async def start_stocks(
        self,
        symbols: str | list[str],
        style: Style = Style(),
        refresh: float = DEFAULT_STOCK_REFRESH,
    ) -> None:
        wanted = sources.parse_symbols(symbols)
        refresh = max(MIN_REFRESH, float(refresh))

        async def make_pages() -> list[str]:
            quotes, failed = await sources.fetch_quotes(self._http(), wanted)
            if not quotes:
                raise sources.SourceError(
                    "No quotes could be fetched for " + ", ".join(failed) + "."
                )
            return [sources.ticker_text(quotes)]

        await self._run_mode(
            "stocks", ", ".join(wanted), replace(style, layout="scroll"), make_pages, lambda: refresh
        )

    @staticmethod
    def _graph_page(day: sources.DayTemperatures) -> Page:
        """A page that draws the day's temperatures instead of writing them."""

        def draw(width: int, height: int) -> render.Rendered:
            image = render.temperature_graph(
                day.hours, day.now, width, height, cool=sources.COOL, warm=sources.WARM
            )
            return render.Rendered(image, False, 0, ())

        return Page(sources.temperature_graph_key(day), draw=draw)

    async def start_weather(
        self,
        locations: str | list[str],
        style: Style = Style(),
        unit: str = "F",
        refresh: float = DEFAULT_WEATHER_REFRESH,
        *,
        with_clock: bool = False,
        dwell: float = DEFAULT_DWELL,
        forecast: bool = False,
        outlook: bool = False,
        sun: bool = False,
        tides: bool = False,
        moon: bool = False,
        hourly: bool = False,
        hourly_step: int = 1,
        daylight: bool = False,
        hourly_hours: int = sources.HOURLY_HOURS,
        alerts: bool = False,
        current: bool = True,
        wind: bool = False,
        graph: bool = False,
    ) -> None:
        """Show the weather for one or more places, one page each.

        ``graph`` adds a page that draws today's temperature as a line from
        midnight to midnight, with the high and low and a dot at this hour.

        ``hourly_hours`` (12, 24 or 36) is how far ahead the hourly pages go.
        ``alerts`` puts each weather alert in force at a place (United States
        only) on a page of its own, ahead of the rest, from when it is issued
        until it ends; they are looked for every two minutes. ``current``
        off leaves out the page with the weather now. ``wind`` adds a page
        with the wind's speed and direction, gusts, and the wind chill when
        it is cold enough to have one.

        ``hourly`` adds each place's coming hours, up to four hours to a page,
        ``hourly_step`` (1, 2 or 3) hours apart. ``daylight`` adds how many
        hours and minutes the sun is up today and tomorrow.

        Each of these adds a page per place: ``forecast`` its next 24 hours,
        ``outlook`` its next three days, ``sun`` its sunrise and sunset, and
        ``tides`` its next high and low tide (United States coasts only).
        ``moon`` adds one page with the moon's phase and ``with_clock`` one
        with the time and date.
        """
        if unit.upper() not in ("F", "C"):
            raise ValueError("The temperature unit must be F or C.")
        if isinstance(hourly_step, str) and hourly_step.strip().isdigit():
            hourly_step = int(hourly_step)
        if hourly_step not in sources.HOURLY_STEPS:
            raise ValueError("The hourly forecast can be 1, 2 or 3 hours apart.")
        if isinstance(hourly_hours, str) and hourly_hours.strip().isdigit():
            hourly_hours = int(hourly_hours)
        if hourly_hours not in sources.HOURLY_SPANS:
            raise ValueError("The hourly forecast can cover 12, 24 or 36 hours.")
        if not (current or wind or graph or forecast or hourly or outlook or sun or daylight or tides or moon or with_clock):
            raise ValueError("Choose at least one kind of weather page.")
        refresh = max(MIN_REFRESH, float(refresh))
        wanted = sources.parse_places(locations)
        places = [await sources.find_place(self._http(), place) for place in wanted]
        stations = (
            [await sources.find_tide_station(self._http(), place) for place in places]
            if tides
            else []
        )
        cache: dict = {"pages": [], "at": 0.0, "alerts": [], "alerts_at": None}

        async def alert_pages() -> list[Page]:
            """The alerts in force, looked up again when the last look is old."""
            now = asyncio.get_running_loop().time()
            if cache["alerts_at"] is None or now - cache["alerts_at"] >= ALERT_REFRESH:
                first = cache["alerts_at"] is None
                cache["alerts_at"] = now
                try:
                    found = []
                    for place in places:
                        for alert in await sources.fetch_alerts(self._http(), place):
                            found.append(Page(sources.alert_text(alert), layout="auto"))
                    cache["alerts"] = found
                except sources.SourceError as err:
                    if first:
                        raise
                    # Keep showing the alerts last heard of.
                    LOGGER.warning("%s", err)
            return cache["alerts"]

        async def make_pages() -> list[str | Page]:
            now = asyncio.get_running_loop().time()
            warnings = await alert_pages() if alerts else []
            if not cache["at"] or now - cache["at"] >= refresh:
                pages = []
                # As many columns as the area has room for: narrower beside a pinned clock.
                per_page = max(2, min(sources.HOURS_PER_PAGE, self.size[0] // 36))
                for number, place in enumerate(places):
                    if current or wind:
                        now_there = await sources.fetch_weather(self._http(), place, unit)
                        if current:
                            pages.append(sources.weather_text(now_there))
                        if wind:
                            pages.append(sources.wind_text(now_there))
                    if graph:
                        day = await sources.fetch_day_temperatures(self._http(), place, unit)
                        pages.append(self._graph_page(day))
                    if forecast or outlook or hourly:
                        ahead = await sources.fetch_forecast(self._http(), place, unit)
                        if forecast:
                            pages.append(sources.next_day_text(ahead))
                        if hourly:
                            pages.extend(
                                Page(text, layout="auto")
                                for text in sources.hourly_texts(
                                    ahead, hourly_step, hourly_hours, per_page
                                )
                            )
                        if outlook:
                            pages.append(Page(sources.outlook_text(ahead), layout="auto"))
                    if sun or daylight:
                        sunlight = await sources.fetch_sun(self._http(), place)
                        if sun:
                            pages.append(sources.sun_text(sunlight))
                        if daylight:
                            pages.append(sources.daylight_text(sunlight))
                    if tides:
                        pages.append(await self._tide_page(place, stations[number]))
                if moon:
                    pages.append(sources.moon_text(sources.moon_phase(datetime.now(timezone.utc))))
                cache["pages"] = pages
                cache["at"] = now or 1e-9
            clock = [clock_text(DEFAULT_CLOCK_FORMAT, datetime.now())] if with_clock else []
            return warnings + clock + cache["pages"]

        # With a clock page, the pages are made again each minute so the time
        # stays right; the forecast itself is only fetched every ``refresh``.
        if with_clock:
            wait = self._until_next_minute
        elif alerts:
            wait = lambda: min(refresh, ALERT_REFRESH)  # noqa: E731
        else:
            wait = lambda: refresh  # noqa: E731
        detail = ", ".join(place.label or place.name for place in places)
        extras = [
            name
            for name, on in (
                ("next 24 hours", forecast),
                ("alerts", alerts),
                ("wind", wind),
                ("temperature graph", graph),
                ("hourly", hourly),
                ("3-day outlook", outlook),
                ("sun", sun),
                ("daylight", daylight),
                ("tides", tides),
                ("moon", moon),
            )
            if on
        ]
        if extras:
            detail += " with " + " and ".join(extras)
        if with_clock:
            detail = "clock and " + detail
        await self._run_mode("weather", detail, style, make_pages, wait, dwell)

    async def _tide_page(self, place: sources.Place, station: sources.TideStation) -> str:
        """The next high and low tide near a place, as text for the sign."""
        try:
            zone = ZoneInfo(place.timezone) if place.timezone else None
        except (ZoneInfoNotFoundError, ValueError):
            zone = None
        now = datetime.now(zone).replace(tzinfo=None)  # NOAA answers in local time
        found = await sources.fetch_tides(self._http(), station, now.date())
        return sources.tide_text(place.label or place.name, found, now)

    @staticmethod
    def _headline_count(count) -> int:
        if isinstance(count, str) and count.strip().isdigit():
            count = int(count)
        if isinstance(count, bool) or not isinstance(count, int):
            raise ValueError("The number of headlines must be a whole number.")
        if not 1 <= count <= sources.MAX_HEADLINES:
            raise ValueError(f"Show between 1 and {sources.MAX_HEADLINES} headlines.")
        return count

    def _drawable(self, text: str, style: Style) -> bool:
        try:
            self.preview(text, style)
        except ValueError:
            return False
        return True

    def _news_ticker(self, headlines: list[sources.Headline], show_source: bool) -> str:
        """As many of the headlines as fit in one scrolling picture."""
        style = Style(layout="scroll")
        for keep in range(len(headlines), 0, -1):
            text = sources.news_ticker_text(headlines[:keep], show_source)
            if self._drawable(text, style):
                return text
        raise sources.SourceError("The headlines are too long to show.")

    async def start_news(
        self,
        feeds: str | list[str],
        style: Style = Style(),
        *,
        count: int = sources.DEFAULT_HEADLINES,
        only: str | list[str] | None = None,
        skip: str | list[str] | None = None,
        ticker: bool = False,
        two_lines: bool = False,
        screens: bool = False,
        show_source: bool = True,
        dwell: float = DEFAULT_NEWS_DWELL,
        refresh: float = DEFAULT_NEWS_REFRESH,
    ) -> None:
        """Show the newest headlines of RSS or Atom feeds.

        Each headline gets the sign to itself in turn, or with ``ticker``
        they all scroll past on one line. With ``two_lines`` a headline
        that is taking its turn is split over two lines of smaller letters.
        With ``screens`` nothing scrolls: a headline fills the sign with two
        lines, and one too long for that continues on the next screen, each
        screen staying ``dwell`` seconds.
        ``only`` and ``skip`` are words to keep or drop headlines by.
        """
        wanted = sources.parse_feeds(feeds)
        count = self._headline_count(count)
        only_words = sources.parse_words(only)
        skip_words = sources.parse_words(skip)
        refresh = max(MIN_REFRESH, float(refresh))
        if sum((bool(ticker), bool(two_lines), bool(screens))) > 1:
            raise ValueError("Choose one of ticker, two_lines and screens.")
        style = replace(
            style, layout="scroll" if ticker else "twoline" if two_lines else "auto"
        )

        async def make_pages() -> list[str]:
            headlines = await sources.fetch_headlines(
                self._http(), wanted, count, only_words, skip_words
            )
            if ticker:
                return [self._news_ticker(headlines, show_source)]
            pages = [sources.headline_text(item, show_source) for item in headlines]
            if screens:
                width, height = self.size
                pages = [
                    part
                    for page in pages
                    for part in render.split_screens(page, width, height, style.font_path)
                ]
            pages = [page for page in pages if self._drawable(page, style)]
            if not pages:
                raise sources.SourceError("The headlines are too long to show.")
            return pages

        detail = ", ".join(
            feed.name or urlsplit(feed.url).hostname or feed.url for feed in wanted
        )
        await self._run_mode("news", detail, style, make_pages, lambda: refresh, dwell)

    async def start_quote(
        self,
        style: Style = Style(),
        *,
        view: str = "screens",
        dwell: float = DEFAULT_QUOTE_DWELL,
    ) -> None:
        """Show the quote of the day and who said it.

        ``view`` is "screens" (still, two lines filling the sign, a long
        quote continuing on the next screen), "twoline" (still if it fits,
        otherwise two lines that scroll) or "scroll" (one line).
        """
        if view not in QUOTE_VIEWS:
            raise ValueError(f"The quote's view must be one of {', '.join(QUOTE_VIEWS)}.")
        style = replace(style, layout={"screens": "auto", "twoline": "twoline", "scroll": "scroll"}[view])

        async def make_pages() -> list[str]:
            found = await sources.fetch_daily_quote(self._http())
            if view != "screens":
                return [sources.quote_text(found)]
            width, height = self.size
            pages = render.split_screens(f'"{found.text}"', width, height, style.font_path)
            # The name gets a screen to itself, so it is never cut in two.
            author = sources.quote_author_text(found)
            return [*pages, author] if author else pages

        await self._run_mode("quote", "", style, make_pages, lambda: QUOTE_REFRESH, dwell)

    async def start_traffic(
        self,
        start: str = sources.DEFAULT_TRAFFIC_START,
        end: str = sources.DEFAULT_TRAFFIC_END,
        roads: str | list[str] = sources.DEFAULT_TRAFFIC_ROADS,
        routes: str | list[str] = sources.DEFAULT_TRAFFIC_ROUTES,
        style: Style = Style(),
        *,
        miles: float = sources.DEFAULT_TRAFFIC_MILES,
        dwell: float = DEFAULT_DWELL,
        refresh: float = DEFAULT_TRAFFIC_REFRESH,
    ) -> None:
        """Show Maryland traffic for a trip: travel times, then incidents.

        ``routes`` names stretches of road the state times, each a page with
        its minutes and speed. ``roads`` are the roads to watch for incidents
        (any road, if empty) in the area between ``start`` and ``end``,
        widened by ``miles``. Each incident is a page; with none, one page
        says so. Maryland only.
        """
        watched = sources.parse_roads(roads)
        timed = sources.parse_routes(routes)
        miles = min(100.0, max(1.0, float(miles)))
        refresh = max(MIN_REFRESH, float(refresh))
        origin = await sources.find_place(self._http(), start)
        target = await sources.find_place(self._http(), end)

        async def make_pages() -> list[str | Page]:
            pages: list[str | Page] = []
            if timed:
                times = await sources.fetch_travel_times(self._http())
                pages.extend(
                    sources.travel_time_text(item)
                    for item in sources.pick_travel_times(times, timed)
                )
            found = sources.incidents_between(
                await sources.fetch_incidents(self._http()), origin, target, watched, miles
            )
            # Two lines that scroll together when the place is too long to stand still.
            pages.extend(
                Page(sources.incident_text(incident), layout="twoline") for incident in found
            )
            if not found:
                pages.append(sources.no_incidents_text(watched))
            return pages

        detail = f"{origin.label or origin.name} to {target.label or target.name}"
        await self._run_mode(
            "traffic", detail, replace(style, layout="auto"), make_pages, lambda: refresh, dwell
        )

    async def traffic_routes(self) -> list[str]:
        """The names of the stretches of road Maryland has travel times for."""
        return sorted(item.name for item in await sources.fetch_travel_times(self._http()))

    async def start_countdown(
        self, target: date | str, label: str = "", style: Style = Style()
    ) -> None:
        if isinstance(target, str):
            target = parse_date(target)
        if target < date.today():
            raise ValueError("The countdown date is in the past.")
        label = " ".join(label.split())
        if len(label) > MAX_LABEL_LENGTH:
            raise ValueError(f"The label is longer than {MAX_LABEL_LENGTH} characters.")

        async def make_pages() -> list[str]:
            return [countdown_text(target, label, date.today())]

        detail = f"{label + ', ' if label else ''}{target.isoformat()}"
        await self._run_mode("countdown", detail, style, make_pages, self._until_next_minute)

    async def start_loop(
        self, items: list[dict], style: Style = Style(), seconds: float = DEFAULT_DWELL
    ) -> None:
        """Take turns between any mix of pages.

        Each item is a dict with a ``type`` (message, clock, weather,
        countdown, stocks, news, quote or worldclock), that type's own fields, and
        optionally ``seconds`` for how long it stays.
        """
        if not isinstance(items, list) or not items:
            raise ValueError("Add at least one page to the loop.")
        if len(items) > MAX_LOOP_ITEMS:
            raise ValueError(f"A loop can have at most {MAX_LOOP_ITEMS} pages.")
        makers = [await self._loop_maker(item) for item in items]
        names = [str(item.get("type")) for item in items]

        async def make_pages() -> list[Page]:
            return [await maker() for maker in makers]

        await self._run_mode(
            "loop", ", ".join(names), style, make_pages, self._until_next_minute, seconds
        )

    async def _loop_maker(self, item: dict) -> Callable[[], Awaitable[Page]]:
        """Check one loop item and return a function that makes its page."""
        if not isinstance(item, dict):
            raise ValueError("Each loop page must be an object with a type.")
        kind = item.get("type")
        seconds = item.get("seconds")
        if seconds in ("", None):
            seconds = None
        else:
            try:
                seconds = min(MAX_DWELL, max(MIN_DWELL, float(seconds)))
            except (TypeError, ValueError):
                raise ValueError("The seconds for a page must be a number.") from None
        color = item.get("color") or None
        if color:
            Style(color=str(color)).checked()

        def cached(fetch: Callable[[], Awaitable[str]], every: float, layout: str | None):
            state = {"text": "", "at": float("-inf")}

            async def make() -> Page:
                now = asyncio.get_running_loop().time()
                if now - state["at"] >= every:
                    state["text"], state["at"] = await fetch(), now
                return Page(state["text"], color, layout, seconds)

            return make

        if kind == "message":
            text = item.get("text")
            if not isinstance(text, str):
                raise ValueError("A message page needs its text.")
            layout = item.get("layout") or None
            self.preview(text, Style(color=color or "white", layout=layout or "auto"))

            async def message() -> Page:
                return Page(text, color, layout, seconds)

            return message
        if kind == "clock":

            async def clock() -> Page:
                return Page(
                    clock_text(DEFAULT_CLOCK_FORMAT, datetime.now()), color, "static", seconds
                )

            return clock
        if kind == "quote":

            async def quote() -> str:
                return sources.quote_text(await sources.fetch_daily_quote(self._http()))

            return cached(quote, QUOTE_REFRESH, "twoline")
        if kind == "moon":

            async def moon() -> Page:
                return Page(
                    sources.moon_text(sources.moon_phase(datetime.now(timezone.utc))),
                    color,
                    None,
                    seconds,
                )

            return moon
        if kind == "countdown":
            target = parse_date(str(item.get("date") or ""))
            label = " ".join(str(item.get("label") or "").split())[:MAX_LABEL_LENGTH]

            async def countdown() -> Page:
                return Page(countdown_text(target, label, date.today()), color, None, seconds)

            return countdown
        if kind == "weather":
            unit = str(item.get("unit") or "F").upper()
            if unit not in ("F", "C"):
                raise ValueError("The temperature unit must be F or C.")
            view = str(item.get("view") or "now")
            if view not in WEATHER_VIEWS:
                raise ValueError(f"A weather page's view must be one of {WEATHER_VIEWS}.")
            place = await sources.find_place(self._http(), str(item.get("place") or ""))
            station = (
                await sources.find_tide_station(self._http(), place) if view == "tides" else None
            )

            async def weather() -> str:
                if view == "sun":
                    return sources.sun_text(await sources.fetch_sun(self._http(), place))
                if view == "daylight":
                    return sources.daylight_text(await sources.fetch_sun(self._http(), place))
                if view == "tides":
                    return await self._tide_page(place, station)
                if view in ("now", "wind"):
                    found = await sources.fetch_weather(self._http(), place, unit)
                    return sources.wind_text(found) if view == "wind" else sources.weather_text(found)
                ahead = await sources.fetch_forecast(self._http(), place, unit)
                return (
                    sources.next_day_text(ahead)
                    if view == "next24"
                    else sources.outlook_text(ahead)
                )

            return cached(weather, DEFAULT_WEATHER_REFRESH, None)
        if kind == "stocks":
            wanted = sources.parse_symbols(item.get("symbols") or "")

            async def stocks() -> str:
                quotes, failed = await sources.fetch_quotes(self._http(), wanted)
                if not quotes:
                    raise sources.SourceError(
                        "No quotes could be fetched for " + ", ".join(failed) + "."
                    )
                return sources.ticker_text(quotes)

            return cached(stocks, DEFAULT_STOCK_REFRESH, "scroll")
        if kind == "news":
            feeds = sources.parse_feeds(item.get("feeds") or "")
            count = self._headline_count(item.get("count") or 3)
            only_words = sources.parse_words(item.get("only"))
            skip_words = sources.parse_words(item.get("skip"))

            async def news() -> str:
                return self._news_ticker(
                    await sources.fetch_headlines(
                        self._http(), feeds, count, only_words, skip_words
                    ),
                    True,
                )

            return cached(news, DEFAULT_NEWS_REFRESH, "scroll")
        if kind == "worldclock":
            wanted_places = sources.parse_places(item.get("places") or "")
            found = [
                await sources.find_clock_place(self._http(), place) for place in wanted_places
            ]

            async def worldclock() -> Page:
                return Page(
                    sources.world_clock_text(found, datetime.now(timezone.utc)),
                    color,
                    "scroll",
                    seconds,
                )

            return worldclock
        raise ValueError(f"Unknown kind of loop page: {kind!r}.")

    async def close(self) -> None:
        async with self._mode_lock:
            await self._stop_mode()
        if self._pin_task:
            self._pin_task.cancel()
        if self._idle_task:
            self._idle_task.cancel()
        async with self._lock:
            await self._drop()
        if self._session and not self._session.closed:
            await self._session.close()
