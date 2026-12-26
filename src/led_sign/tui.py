"""A terminal app for the sign.

Like the MCP server, it talks to the web app's HTTP API instead of to
Bluetooth, because the sign accepts one connection and the web app holds it.
Start the web app first (``uv run sign-web``), then run ``uv run sign-tui``.
"""

from __future__ import annotations

import argparse
import base64
import io
import os
from dataclasses import dataclass

import aiohttp
from PIL import Image
from rich.color import Color
from rich.style import Style
from rich.text import Text
from textual.app import App, ComposeResult
from textual.containers import Horizontal, VerticalScroll
from textual.widgets import (
    Button,
    Checkbox,
    Footer,
    Input,
    Label,
    Select,
    Static,
    TabbedContent,
    TabPane,
)

DEFAULT_URL = "http://127.0.0.1:8000"
TIMEOUT = aiohttp.ClientTimeout(total=90)
STATUS_EVERY = 2.0  # seconds between looks at what the sign is showing
SCROLL_EVERY = 0.08  # seconds between steps of a scrolling picture
SCROLL_STEP = 2  # pixels a step
SCROLL_GAP = 24  # dark columns between the end of a scrolling picture and its start


class SignAppError(Exception):
    """The web app refused a request or could not be reached."""


class SignClient:
    """The web app's JSON API."""

    def __init__(self, url: str = DEFAULT_URL) -> None:
        self.url = url.rstrip("/")
        self._session: aiohttp.ClientSession | None = None

    async def call(self, method: str, path: str, body: dict | None = None) -> dict:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=TIMEOUT)
        try:
            async with self._session.request(method, self.url + path, json=body) as response:
                if response.status == 404:
                    return {}
                data = await response.json(content_type=None)
        except aiohttp.ClientConnectionError:
            raise SignAppError(
                f"The sign's web app is not running at {self.url}. Start it with: uv run sign-web"
            ) from None
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise SignAppError(f"The sign's web app did not answer properly: {err}") from None
        if response.status >= 400:
            raise SignAppError(str(data.get("error") if isinstance(data, dict) else data))
        return data

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()


# --- drawing the sign in the terminal ------------------------------------


def _picture(data_url: str) -> Image.Image:
    return Image.open(io.BytesIO(base64.b64decode(data_url.split(",", 1)[1]))).convert("RGB")


def _window(picture: Image.Image, width: int, offset: int) -> Image.Image:
    """``width`` columns of a picture that scrolls left, ``offset`` pixels in."""
    if picture.width <= width:
        return picture
    lap = picture.width + SCROLL_GAP
    out = Image.new("RGB", (width, picture.height), "black")
    start = offset % lap
    out.paste(picture, (-start, 0))
    out.paste(picture, (lap - start, 0))
    return out


def compose_sign(screen: dict, offset: int = 0) -> Image.Image:
    """The whole sign from an ``/api/screen`` answer: the content between any pinned areas."""
    width, height = int(screen["sign_width"]), int(screen["sign_height"])
    sign = Image.new("RGB", (width, height), "black")
    pins = screen.get("pins") or []
    left = 0
    right = width
    for pin in pins:
        area = _window(_picture(pin["image"]), int(pin["width"]), offset if pin.get("scroll") else 0)
        if pin["side"] == "left":
            sign.paste(area, (left, 0))
            left += int(pin["width"])
        else:
            right -= int(pin["width"])
            sign.paste(area, (right, 0))
    content = _picture(screen["image"])
    sign.paste(_window(content, right - left, offset if screen.get("scroll") else 0), (left, 0))
    return sign


def sign_text(picture: Image.Image, columns: int) -> Text:
    """Draw a picture with half-block characters: one character is one pixel wide and two tall.

    A terminal narrower than the picture gets it shrunk to fit.
    """
    columns = max(8, columns)
    if picture.width > columns:
        shrink = -(-picture.width // columns)
        picture = picture.resize(
            (picture.width // shrink, max(2, picture.height // shrink)), Image.BOX
        )
    if picture.height % 2:
        taller = Image.new("RGB", (picture.width, picture.height + 1), "black")
        taller.paste(picture, (0, 0))
        picture = taller
    pixels = picture.load()
    text = Text(no_wrap=True)
    for y in range(0, picture.height, 2):
        for x in range(picture.width):
            top, bottom = pixels[x, y], pixels[x, y + 1]
            text.append("\u2580", Style(color=Color.from_rgb(*top), bgcolor=Color.from_rgb(*bottom)))
        if y + 2 < picture.height:
            text.append("\n")
    return text


# --- the forms -----------------------------------------------------------


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    kind: str = "text"  # "text", "check" or "choice"
    default: str | bool = ""
    choices: tuple[str, ...] = ()
    hint: str = ""


@dataclass(frozen=True)
class Form:
    name: str
    title: str
    path: str
    fields: tuple[Field, ...] = ()
    button: str = "Show on the sign"
    note: str = ""


FORMS = (
    Form(
        "message", "Message", "/api/message",
        (
            Field("text", "Text", hint="{red} changes colour, {} changes back, \\n starts a line"),
            Field("color", "Colour", default="white", hint="a name or #rrggbb"),
            Field("layout", "Layout", "choice", "auto", ("auto", "static", "scroll", "twoline")),
        ),
    ),
    Form("clock", "Clock", "/api/clock", note="The time and date, kept up to date."),
    Form(
        "worldclock", "World clock", "/api/worldclock",
        (
            Field("places", "Places", default="Washington DC, London, Tokyo"),
            Field("columns", "Several places side by side", "check"),
        ),
    ),
    Form(
        "weather", "Weather", "/api/weather",
        (
            Field("locations", "Places", hint="towns or ZIP codes, separated by semicolons"),
            Field("unit", "Unit", "choice", "F", ("F", "C")),
            Field("current", "The weather now", "check", True),
            Field("wind", "Wind, gusts and wind chill", "check"),
            Field("graph", "Graph of today's temperature", "check"),
            Field("hourly", "Hour by hour", "check"),
            Field("hourly_hours", "Hours ahead", "choice", "12", ("12", "24", "36")),
            Field("forecast", "Next 24 hours", "check"),
            Field("outlook", "3-day outlook", "check"),
            Field("sun", "Sunrise and sunset", "check"),
            Field("daylight", "Hours of daylight", "check"),
            Field("moon", "Phase of the moon", "check"),
            Field("alerts", "Weather alerts (United States)", "check"),
            Field("with_clock", "A page with the time and date", "check"),
        ),
    ),
    Form("stocks", "Stocks", "/api/stocks", (Field("symbols", "Symbols", default="AAPL, MSFT"),)),
    Form(
        "news", "News", "/api/news",
        (
            Field("feeds", "Feeds", default="BBC", hint="names from the web page's list, or feed addresses"),
            Field("ticker", "One scrolling line of headlines", "check"),
            Field("two_lines", "Scroll long headlines on two lines", "check"),
            Field("screens", "One story at a time, filling the sign", "check"),
        ),
    ),
    Form(
        "traffic", "Traffic", "/api/traffic",
        (
            Field("start", "From", hint="empty for 21771"),
            Field("end", "To", hint="empty for Gaithersburg, MD"),
            Field("roads", "Roads to watch", hint="empty for I-270; I-70; MD 27"),
            Field("routes", "Timed stretches", hint="empty for I-270 South, I-70 to I-370"),
        ),
        note="Maryland only: travel times and incidents from the state's CHART feeds.",
    ),
    Form("quote", "Quote", "/api/quote", note="The quote of the day."),
    Form(
        "countdown", "Countdown", "/api/countdown",
        (Field("date", "Date", hint="YYYY-MM-DD"), Field("label", "Label")),
    ),
    Form(
        "pin", "Pin", "/api/pin",
        (
            Field("enabled", "Pin the time and temperature to one end", "check", True),
            Field("side", "Side", "choice", "right", ("left", "right")),
            Field("size", "Size", "choice", "quarter", ("small", "quarter", "third")),
            Field("edge", "Set apart by", "choice", "line", ("line", "shade", "none")),
            Field("shade", "Shade colour", default="#001133"),
            Field("place", "Place for the temperature", hint="empty to pin only the time"),
            Field("unit", "Unit", "choice", "F", ("F", "C")),
            Field("symbols", "Stocks at the other end", hint="empty for none"),
        ),
        button="Apply",
        note="Everything else is shown in the rest of the sign.",
    ),
)
NUMBERS = {"hourly_hours"}


def describe(status: dict) -> str:
    """One line saying what the sign is showing."""
    sign = status.get("sign")
    name = f"{sign['name']} {sign['width']}x{sign['height']}" if sign else "No sign found yet"
    mode = status.get("mode") or "idle"
    showing = "nothing sent yet" if not status.get("sent_at") else mode
    if status.get("detail"):
        showing += f": {status['detail']}"
    if (status.get("pages") or 1) > 1:
        showing += f" ({status['pages']} pages)"
    pin = status.get("pin")
    pinned = f"  |  pinned {pin['side']}, {pin['size']}" if pin else ""
    link = "connected" if status.get("connected") else "not connected"
    return f"{name} ({link})  |  {showing}{pinned}"


class SignTui(App):
    """Show what is on the sign and change it."""

    TITLE = "LED Sign"
    CSS = """
    #sign { height: auto; margin: 1 1 0 1; background: black; }
    #status { margin: 0 1; color: $text-muted; }
    #error { margin: 0 1; color: $error; }
    TabbedContent { height: 1fr; }
    .field { height: auto; margin: 0 1; }
    .field Label { width: 30; padding: 1 1 0 0; }
    .field Input { width: 1fr; }
    .field Select { width: 30; }
    .note { margin: 1 1 0 1; color: $text-muted; }
    Checkbox.field { border: none; height: 1; padding: 0; margin: 0 1; }
    Checkbox.field:focus { border: none; text-style: bold; }
    .send { margin: 1; }
    """
    BINDINGS = [
        ("ctrl+s", "stop", "Stop updating"),
        ("f5", "refresh", "Refresh"),
        ("ctrl+q", "quit", "Quit"),
    ]

    def __init__(self, client: SignClient | None = None) -> None:
        super().__init__()
        self.client = client or SignClient()
        self.status: dict = {}
        self.screen_data: dict | None = None
        self._shown_key: tuple | None = None
        self._offset = 0
        self._pin_filled = False

    # --- layout ----------------------------------------------------------

    def compose(self) -> ComposeResult:
        yield Static("", id="sign")
        yield Static("Looking for the sign's web app…", id="status")
        yield Static("", id="error")
        with TabbedContent():
            for form in FORMS:
                with TabPane(form.title, id=f"tab-{form.name}"):
                    with VerticalScroll():
                        if form.note:
                            yield Static(form.note, classes="note")
                        for field in form.fields:
                            yield from self._field(form, field)
                        yield Button(form.button, id=f"send-{form.name}", variant="primary", classes="send")
        yield Footer()

    @staticmethod
    def _field(form: Form, field: Field) -> ComposeResult:
        ident = f"{form.name}-{field.key}"
        if field.kind == "check":
            yield Checkbox(field.label, bool(field.default), id=ident, classes="field")
            return
        with Horizontal(classes="field"):
            yield Label(field.label)
            if field.kind == "choice":
                yield Select(
                    [(choice, choice) for choice in field.choices],
                    value=field.default, allow_blank=False, id=ident,
                )
            else:
                yield Input(str(field.default), placeholder=field.hint, id=ident)

    async def on_mount(self) -> None:
        self.set_interval(STATUS_EVERY, self.action_refresh)
        self.set_interval(SCROLL_EVERY, self._scroll)
        self.action_refresh()

    async def on_unmount(self) -> None:
        await self.client.close()

    # --- what the sign is showing ----------------------------------------

    def action_refresh(self) -> None:
        self.run_worker(self._refresh(), exclusive=True, group="status")

    async def _refresh(self) -> None:
        try:
            status = await self.client.call("GET", "/api/status")
            key = (status.get("sent_at"), status.get("text"), str(status.get("pin")))
            if key != self._shown_key:
                self.screen_data = await self.client.call("GET", "/api/screen") or None
                self._shown_key, self._offset = key, 0
        except SignAppError as err:
            self.status, self.screen_data, self._shown_key = {}, None, None
            self.query_one("#status", Static).update(str(err))
            self._draw()
            return
        self.status = status
        self.query_one("#status", Static).update(describe(status))
        if status.get("error"):
            self.query_one("#error", Static).update(status["error"])
        self._fill_pin(status.get("pin"))
        self._draw()

    def _fill_pin(self, pin: dict | None) -> None:
        """Start the Pin tab from what the app has, once."""
        if self._pin_filled:
            return
        self._pin_filled = True
        self.query_one("#pin-enabled", Checkbox).value = bool(pin)
        for key in ("side", "size", "edge", "unit") if pin else ():
            self.query_one(f"#pin-{key}", Select).value = pin[key]
        for key in ("shade", "place", "symbols") if pin else ():
            self.query_one(f"#pin-{key}", Input).value = pin.get(key) or ""

    def _scroll(self) -> None:
        data = self.screen_data
        if data and (data.get("scroll") or any(pin.get("scroll") for pin in data.get("pins") or [])):
            self._offset += SCROLL_STEP
            self._draw()

    def _draw(self) -> None:
        sign = self.query_one("#sign", Static)
        if not self.screen_data:
            sign.update(Text("Nothing has been sent to the sign from the app yet.", style="dim"))
            return
        sign.update(sign_text(compose_sign(self.screen_data, self._offset), self.size.width - 2))

    # --- changing it -----------------------------------------------------

    def body(self, form: Form) -> dict:
        """The request for a form, from what is typed and ticked in it."""
        out: dict = {}
        for field in form.fields:
            widget = self.query_one(f"#{form.name}-{field.key}")
            if field.kind == "check":
                out[field.key] = bool(widget.value)
            elif field.kind == "choice":
                out[field.key] = int(widget.value) if field.key in NUMBERS else widget.value
            elif widget.value.strip() or field.key == "text":
                out[field.key] = widget.value.strip()
        return out

    def on_button_pressed(self, event: Button.Pressed) -> None:
        name = (event.button.id or "").removeprefix("send-")
        form = next((form for form in FORMS if form.name == name), None)
        if form:
            self.run_worker(self._post(form.path, self.body(form), f"{form.title}…"), group="send")

    def action_stop(self) -> None:
        self.run_worker(self._post("/api/stop", {}, "Stopping…"), group="send")

    async def _post(self, path: str, body: dict, doing: str) -> None:
        error = self.query_one("#error", Static)
        error.update(Text(doing, style="dim"))
        try:
            await self.client.call("POST", path, body)
        except SignAppError as err:
            error.update(str(err))
            return
        error.update("")
        await self._refresh()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="sign-tui", description="Control the LED sign from the terminal."
    )
    parser.add_argument(
        "--url",
        default=os.environ.get("LED_SIGN_URL", DEFAULT_URL),
        help="where the sign's web app is running (default: %(default)s)",
    )
    args = parser.parse_args(argv)
    SignTui(SignClient(args.url)).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
