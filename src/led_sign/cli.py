"""Command line: type a sentence, see it on the sign."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from datetime import date, datetime

from bleak.exc import BleakError
from PIL import ImageColor

from . import render, sources
from .controller import (
    DEFAULT_CLOCK_FORMAT,
    DEFAULT_SIZE,
    DEFAULT_SPEED,
    SEND_ERRORS,
    SignController,
    Style,
    clock_text,
    countdown_text,
    parse_date,
    with_line_breaks,
)

__all__ = ["build_parser", "clock_text", "main"]

ERRORS = (ValueError, sources.SourceError, *SEND_ERRORS, BleakError)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sign",
        description="Show a sentence on a CoolLEDUX Bluetooth LED sign. "
        "With no text, it asks for one sentence after another. "
        "Write \\n in the text to start a new line, and {red} or {#ff8800} "
        "to change colour ({} changes it back).",
    )
    parser.add_argument("text", nargs="*", help="the sentence to show")
    live = parser.add_argument_group("live modes (they run until Ctrl-C)")
    live.add_argument("--clock", action="store_true", help="show the time and date")
    live.add_argument("--clock-format", default=DEFAULT_CLOCK_FORMAT, metavar="FORMAT", help="strftime format for --clock; {hour} is the 12-hour hour and {day} the day of the month, both without a leading zero")
    live.add_argument("--world-clock", metavar="PLACES", help='scroll the time in several places, for example "UTC; DC; London"')
    live.add_argument("--stocks", metavar="SYMBOLS", help='scroll a stock ticker, for example "AAPL, MSFT"')
    live.add_argument("--weather", metavar="PLACES", help='show the weather for towns or postal codes, for example "Baltimore; 90210"')
    live.add_argument("--quote", action="store_true", help="show the quote of the day on still two-line screens (add --scroll to scroll it on one line)")
    live.add_argument("--news", metavar="FEEDS", help='show headlines from RSS or Atom feeds: web addresses, or names such as "BBC, NPR"')
    live.add_argument("--headlines", type=int, default=sources.DEFAULT_HEADLINES, metavar="N", help=f"with --news: how many headlines (default: {sources.DEFAULT_HEADLINES})")
    live.add_argument("--only", default="", metavar="WORDS", help="with --news: keep only headlines that mention one of these comma-separated words")
    live.add_argument("--skip", default="", metavar="WORDS", help="with --news: drop headlines that mention one of these comma-separated words")
    live.add_argument("--ticker", action="store_true", help="with --news: scroll all the headlines on one line instead of one at a time")
    live.add_argument("--two-lines", action="store_true", help="with --news: split each headline over two lines of smaller letters")
    live.add_argument("--screens", action="store_true", help="with --news: no scrolling; each headline fills the sign with two lines and continues on the next screen")
    live.add_argument("--columns", action="store_true", help="with --world-clock: three places side by side, standing still, instead of scrolling")
    live.add_argument("--with-clock", action="store_true", help="with --weather: take turns with the time and date")
    live.add_argument("--forecast", action="store_true", help="with --weather: add a page for the next 24 hours")
    live.add_argument("--hourly", type=int, choices=(1, 2, 3), metavar="STEP", help="with --weather: add the next 36 hours, four to a page, STEP (1, 2 or 3) hours apart")
    live.add_argument("--daylight", action="store_true", help="with --weather: add the hours and minutes of daylight today and tomorrow")
    live.add_argument("--sun", action="store_true", help="with --weather: add sunrise and sunset")
    live.add_argument("--tides", action="store_true", help="with --weather: add the next high and low tide (United States coasts)")
    live.add_argument("--moon", action="store_true", help="with --weather: add the phase of the moon")
    live.add_argument("--outlook", action="store_true", help="with --weather: add a page for the next three days")
    live.add_argument("--unit", choices=("F", "C"), default="F", help="temperature unit for --weather (default: F)")
    live.add_argument("--countdown", metavar="YYYY-MM-DD", help="count the days down to a date")
    live.add_argument("--label", default="", help="what --countdown is counting down to")
    parser.add_argument("-c", "--color", default="white", help="text colour, a name or #rrggbb (default: white)")
    parser.add_argument("-b", "--background", default="black", help="background colour (default: black)")
    layout = parser.add_mutually_exclusive_group()
    layout.add_argument("--scroll", action="store_true", help="always scroll the text")
    layout.add_argument("--static", action="store_true", help="never scroll; fail if the text does not fit")
    parser.add_argument("--image", metavar="FILE", help="show a picture file instead of text")
    parser.add_argument("--fit", choices=render.IMAGE_FITS, default="fit", help="with --image: fit (all of it), fill (crop to cover), stretch, or scroll (default: fit)")
    parser.add_argument("--speed", type=int, default=DEFAULT_SPEED, help=f"scroll speed, 0 to 255, higher is faster (default: {DEFAULT_SPEED})")
    parser.add_argument("--font", help="path to a .ttf or .otf font file")
    parser.add_argument("--address", help="Bluetooth address of the sign, if more than one is in range")
    parser.add_argument("--scan", action="store_true", help="list the signs in range and exit")
    parser.add_argument("--preview", metavar="FILE.png", help="save the picture to a file instead of sending it")
    parser.add_argument("--size", metavar="WxH", help="sign size for --preview (default: 144x24)")
    parser.add_argument("--debug", action="store_true", help="log the Bluetooth traffic")
    return parser


def _style(args: argparse.Namespace) -> Style:
    layout = "scroll" if args.scroll else "static" if args.static else "auto"
    return Style(args.color, args.background, layout, args.speed, args.font).checked()


def _describe(rendered: render.Rendered) -> str:
    if rendered.scroll:
        return f"scrolling, {rendered.image.width} pixels wide"
    count = len(rendered.lines)
    return "one line" if count == 1 else f"{count} lines"


async def _connect(args: argparse.Namespace) -> SignController:
    controller = SignController(args.address)
    print("Looking for the sign...", file=sys.stderr)
    try:
        info = await controller.locate()
    except BaseException:
        await controller.close()
        raise
    print(f"Found {info.name} ({info.width}x{info.height}).", file=sys.stderr)
    return controller


async def _once(args: argparse.Namespace, text: str) -> int:
    controller = await _connect(args)
    try:
        rendered = await controller.show_message(text, _style(args))
        print(f"Sent ({_describe(rendered)}).", file=sys.stderr)
    finally:
        await controller.close()
    return 0


async def _image(args: argparse.Namespace, data: bytes) -> int:
    controller = await _connect(args)
    try:
        rendered = await controller.show_image(data, args.fit, _style(args))
        moving = f"scrolling, {rendered.image.width} pixels wide" if rendered.scroll else "still"
        print(f"Sent the image ({moving}).", file=sys.stderr)
    finally:
        await controller.close()
    return 0


async def _interactive(args: argparse.Namespace) -> int:
    controller = await _connect(args)
    print("Type a sentence and press Enter. An empty line or Ctrl-D quits.", file=sys.stderr)
    loop = asyncio.get_running_loop()
    try:
        while True:
            try:
                text = await loop.run_in_executor(None, input, "sign> ")
            except EOFError:
                print(file=sys.stderr)
                break
            if not text.strip():
                break
            try:
                rendered = await controller.show_message(text, _style(args))
                print(f"Sent ({_describe(rendered)}).", file=sys.stderr)
            except ERRORS as err:
                print(f"Error: {err}", file=sys.stderr)
    finally:
        await controller.close()
    return 0


async def _live(args: argparse.Namespace) -> int:
    """Start one live mode and keep it running until interrupted."""
    controller = await _connect(args)
    style = _style(args)
    try:
        if args.clock:
            await controller.start_clock(style, args.clock_format)
        elif args.world_clock:
            await controller.start_world_clock(args.world_clock, style, columns=args.columns)
        elif args.stocks:
            await controller.start_stocks(args.stocks, style)
        elif args.weather:
            await controller.start_weather(
                args.weather, style, args.unit, with_clock=args.with_clock,
                forecast=args.forecast, outlook=args.outlook,
                sun=args.sun, tides=args.tides, moon=args.moon,
                hourly=bool(args.hourly), hourly_step=args.hourly or 1,
                daylight=args.daylight,
            )
        elif args.quote:
            await controller.start_quote(style, view="scroll" if args.scroll else "screens")
        elif args.news:
            await controller.start_news(
                args.news, style, count=args.headlines, only=args.only, skip=args.skip,
                ticker=args.ticker, two_lines=args.two_lines,
                screens=args.screens, dwell=6.0 if args.screens else 20.0,
            )
        else:
            await controller.start_countdown(args.countdown, args.label, style)
        print(f"Showing {controller.mode}: {controller.detail or controller.text!r}", file=sys.stderr)
        print("Press Ctrl-C to stop.", file=sys.stderr)
        reported = ""
        while True:
            await asyncio.sleep(5)
            if controller.error and controller.error != reported:
                print(f"Error: {controller.error} Trying again.", file=sys.stderr)
            reported = controller.error
    finally:
        await controller.close()


async def _scan() -> int:
    from . import ble

    print("Scanning...", file=sys.stderr)
    signs = await ble.scan()
    if not signs:
        print("No signs found.", file=sys.stderr)
        return 1
    for info, rssi in signs:
        print(f"{info.address}  {info.name}  {info.width}x{info.height}  firmware {info.firmware}  {rssi} dBm")
    return 0


def _preview(args: argparse.Namespace, text: str) -> int:
    width, height = DEFAULT_SIZE
    if args.size:
        try:
            width, height = (int(part) for part in args.size.lower().split("x"))
        except ValueError:
            raise ValueError("--size must look like 144x24") from None
        if width <= 0 or height <= 0:
            raise ValueError("--size must look like 144x24")
    style = _style(args)
    rendered = render.render_text(
        with_line_breaks(text),
        width,
        height,
        color=style.color,
        background=style.background,
        font_path=style.font_path,
        layout=style.layout,
    )
    render.save_preview(rendered.image, args.preview)
    print(f"Saved {args.preview} ({_describe(rendered)}).", file=sys.stderr)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("bleak").setLevel(logging.WARNING)
    if not 0 <= args.speed <= 255:
        parser.error("--speed must be between 0 and 255")
    for option in (args.color, args.background):
        try:
            ImageColor.getrgb(option)
        except ValueError:
            parser.error(f"unknown colour: {option}")

    text = " ".join(args.text)
    live = [
        name
        for name, on in (
            ("--clock", args.clock),
            ("--world-clock", args.world_clock),
            ("--stocks", args.stocks),
            ("--weather", args.weather),
            ("--news", args.news),
            ("--quote", args.quote),
            ("--countdown", args.countdown),
        )
        if on
    ]
    if len(live) > 1:
        parser.error(f"use only one of {', '.join(live)}")
    if live and text.strip():
        parser.error(f"{live[0]} does not take text")
    if args.columns and not args.world_clock:
        parser.error("--columns goes with --world-clock")
    if (args.only or args.skip or args.ticker or args.two_lines or args.screens) and not args.news:
        parser.error("--only, --skip, --ticker, --two-lines and --screens go with --news")
    if args.ticker + args.two_lines + args.screens > 1:
        parser.error("use only one of --ticker, --two-lines and --screens")
    if args.with_clock and not args.weather:
        parser.error("--with-clock goes with --weather")
    if (args.forecast or args.outlook or args.sun or args.tides or args.moon or args.hourly or args.daylight) and not args.weather:
        parser.error("--forecast, --hourly, --outlook, --sun, --daylight, --tides and --moon go with --weather")

    try:
        if args.scan:
            return asyncio.run(_scan())
        if args.image:
            if live or text.strip():
                parser.error("--image cannot be used with text or a live mode")
            try:
                data = open(args.image, "rb").read()
            except OSError as err:
                raise ValueError(f"Cannot read {args.image}: {err.strerror or err}") from None
            if args.preview:
                width, height = DEFAULT_SIZE
                rendered = render.render_image(
                    render.open_image(data), width, height, args.fit, args.background
                )
                render.save_preview(rendered.image, args.preview)
                print(f"Saved {args.preview}.", file=sys.stderr)
                return 0
            return asyncio.run(_image(args, data))
        if args.preview:
            if args.clock:
                text = clock_text(args.clock_format, datetime.now())
            elif args.countdown:
                text = countdown_text(parse_date(args.countdown), args.label, date.today())
            elif live:
                parser.error(f"--preview cannot be used with {live[0]}")
            if not text.strip():
                parser.error("--preview needs the text on the command line")
            return _preview(args, text)
        if live:
            if args.clock:
                clock_text(args.clock_format, datetime.now())  # reject a bad format
            return asyncio.run(_live(args))
        if text.strip():
            return asyncio.run(_once(args, text))
        return asyncio.run(_interactive(args))
    except KeyboardInterrupt:
        print(file=sys.stderr)
        return 130
    except ERRORS as err:
        print(f"Error: {err}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
