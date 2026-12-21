"""Command line: type a sentence, see it on the sign."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from datetime import datetime

from bleak.exc import BleakError
from PIL import ImageColor

from . import ble, protocol, render

DEFAULT_SPEED = 225
# Time on the first line, date on the second, for example "7:05 PM" and
# "Sun Dec 20". Day and hour are formatted in code, so no padding is needed.
DEFAULT_CLOCK_FORMAT = "{hour}:%M %p\\n%a %b {day}"
# Used with --preview when no sign is asked for its size.
DEFAULT_SIZE = (144, 24)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sign",
        description="Show a sentence on a CoolLEDUX Bluetooth LED sign. "
        "With no text, it asks for one sentence after another. "
        "Write \\n in the text to start a new line.",
    )
    parser.add_argument("text", nargs="*", help="the sentence to show")
    parser.add_argument("--clock", action="store_true", help="show the time and date, and keep them up to date until Ctrl-C")
    parser.add_argument(
        "--clock-format",
        default=DEFAULT_CLOCK_FORMAT,
        metavar="FORMAT",
        help="strftime format for --clock; {hour} is the 12-hour hour and {day} "
        "the day of the month, both without a leading zero",
    )
    parser.add_argument("-c", "--color", default="white", help="text colour, a name or #rrggbb (default: white)")
    parser.add_argument("-b", "--background", default="black", help="background colour (default: black)")
    layout = parser.add_mutually_exclusive_group()
    layout.add_argument("--scroll", action="store_true", help="always scroll the text")
    layout.add_argument("--static", action="store_true", help="never scroll; fail if the text does not fit")
    parser.add_argument("--speed", type=int, default=DEFAULT_SPEED, help=f"scroll speed, 0 to 255 (default: {DEFAULT_SPEED})")
    parser.add_argument("--font", help="path to a .ttf or .otf font file")
    parser.add_argument("--address", help="Bluetooth address of the sign, if more than one is in range")
    parser.add_argument("--scan", action="store_true", help="list the signs in range and exit")
    parser.add_argument("--preview", metavar="FILE.png", help="save the picture to a file instead of sending it")
    parser.add_argument("--size", metavar="WxH", help="sign size for --preview (default: 144x24)")
    parser.add_argument("--debug", action="store_true", help="log the Bluetooth traffic")
    return parser


def _layout(args: argparse.Namespace) -> str:
    if args.scroll:
        return "scroll"
    if args.static:
        return "static"
    return "auto"


def _render(args: argparse.Namespace, text: str, width: int, height: int) -> render.Rendered:
    return render.render_text(
        text,
        width,
        height,
        color=args.color,
        background=args.background,
        font_path=args.font,
        layout=_layout(args),
    )


def _describe(rendered: render.Rendered) -> str:
    if rendered.scroll:
        return f"scrolling, {rendered.image.width} pixels wide"
    count = len(rendered.lines)
    return "one line" if count == 1 else f"{count} lines"


def _transfer(args: argparse.Namespace, rendered: render.Rendered, info: protocol.SignInfo) -> protocol.Transfer:
    return protocol.picture_transfer(
        render.to_rgb444(rendered.image),
        info.width,
        info.height,
        mode=protocol.MODE_SCROLL_LEFT if rendered.scroll else protocol.MODE_STATIC,
        speed=args.speed if rendered.scroll else 0,
    )


async def _connect(args: argparse.Namespace) -> ble.Sign:
    print("Looking for the sign...", file=sys.stderr)
    device, info = await ble.find_sign(args.address)
    if not info.is_ux:
        raise ble.SignError(
            f"Found a {info.name} sign, but only the CoolLEDUX family is supported."
        )
    sign = ble.Sign(device, info)
    await sign.connect()
    print(f"Connected to {info.name} ({info.width}x{info.height}).", file=sys.stderr)
    return sign


def _with_line_breaks(text: str) -> str:
    """Turn the two characters backslash-n into a real line break."""
    return text.replace("\\n", "\n")


def clock_text(fmt: str, now: datetime) -> str:
    filled = fmt.replace("{hour}", str(now.hour % 12 or 12)).replace("{day}", str(now.day))
    return now.strftime(_with_line_breaks(filled))


async def _show(args: argparse.Namespace, sign: ble.Sign, text: str) -> None:
    text = _with_line_breaks(text)
    rendered = _render(args, text, sign.info.width, sign.info.height)
    await sign.send(_transfer(args, rendered, sign.info))
    print(f"Sent ({_describe(rendered)}).", file=sys.stderr)


async def _interactive(args: argparse.Namespace) -> int:
    sign = await _connect(args)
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
                if not sign.is_connected:
                    await sign.disconnect()
                    sign = await _connect(args)
                await _show(args, sign, text)
            except (ValueError, ble.SignError, ble.SignNotFound, BleakError, TimeoutError) as err:
                print(f"Error: {err}", file=sys.stderr)
    finally:
        await sign.disconnect()
    return 0


async def _clock(args: argparse.Namespace) -> int:
    """Show the time and date, and send them again whenever they change."""
    sign = await _connect(args)
    print("Showing the clock. Press Ctrl-C to stop.", file=sys.stderr)
    shown = None
    try:
        while True:
            text = clock_text(args.clock_format, datetime.now())
            if text != shown:
                try:
                    if not sign.is_connected:
                        await sign.disconnect()
                        sign = await _connect(args)
                    await _show(args, sign, text)
                    shown = text
                except (ble.SignError, ble.SignNotFound, BleakError, TimeoutError) as err:
                    print(f"Error: {err} Trying again shortly.", file=sys.stderr)
                    await asyncio.sleep(10)
                    continue
            # Wake just after the next minute starts.
            await asyncio.sleep(60 - datetime.now().second + 0.2)
    finally:
        await sign.disconnect()


async def _once(args: argparse.Namespace, text: str) -> int:
    sign = await _connect(args)
    try:
        await _show(args, sign, text)
    finally:
        await sign.disconnect()
    return 0


async def _scan() -> int:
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
    rendered = _render(args, _with_line_breaks(text), width, height)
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
    if args.clock:
        if text.strip():
            parser.error("--clock does not take text")
        try:
            text = clock_text(args.clock_format, datetime.now())
        except ValueError as err:
            parser.error(f"bad --clock-format: {err}")
    if args.preview and not text.strip():
        parser.error("--preview needs the text on the command line")

    try:
        if args.scan:
            return asyncio.run(_scan())
        if args.preview:
            return _preview(args, text)
        if args.clock:
            return asyncio.run(_clock(args))
        if text.strip():
            return asyncio.run(_once(args, text))
        return asyncio.run(_interactive(args))
    except KeyboardInterrupt:
        print(file=sys.stderr)
        return 130
    except (ValueError, OSError, ble.SignError, ble.SignNotFound, BleakError, TimeoutError) as err:
        print(f"Error: {err}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
