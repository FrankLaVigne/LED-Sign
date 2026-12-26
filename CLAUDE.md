# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

The project uses uv; there is no separate build or lint step.

```sh
uv run pytest                                  # all tests
uv run pytest tests/test_protocol.py::test_reply_checks   # one test
uv run sign-web                                # web app at http://127.0.0.1:8000
uv run sign "Hello world"                      # send text from the command line
uv run sign --preview out.png "Hello world"    # render to a file, no sign needed
uv run sign --debug "Hi"                       # log every packet sent and received
uv run sign --scan                             # list signs in range
uv run sign-mcp                                # MCP server (needs sign-web running)
uv run sign-tui                                # terminal app (needs sign-web running)
```

Anything that talks to the sign needs it powered on, in range, and not connected to the CoolLED1248 phone app. Only one process can hold the sign, so do not run `sign` while `sign-web` is running. Tests never touch Bluetooth or the network; `tests/fakes.py` stands in for the sign.

`index.html` is read from disk on each request, so page edits show on reload. Python changes need `sign-web` restarted.

## Project state

The sign is a sasecgo P5-001 (32" × 6", P5 full-colour RGB), which is a **CoolLEDUX** device, 144×24 pixels, firmware 50. A web app, a command line and an MCP server show messages, pictures, emoji, a clock, a world clock, a stock ticker, weather, news headlines, a quote of the day and a countdown. The time and temperature can be pinned to one end of the sign, with stocks at the other, while everything else uses the middle. `NOTES.md` is the research log; `README.md` is the public overview.

## Architecture

Everything is in `src/led_sign`. The layers, bottom up:

- `protocol.py` and `lzss.py`: pure bytes. They build the frames for a CoolLEDUX picture transfer (start packet, LZSS-compressed data packets, play) and check the sign's replies.
- `ble.py`: the only module that imports bleak. It finds the sign, reads its size from the advertisement, and sends a `Transfer` while waiting for each acknowledgement.
- `render.py`: text → a PIL image sized for the sign, and image → RGB444 bytes. It picks the layout (one line, two lines, or a wide picture to scroll), draws emoji from the system colour-emoji font (shaped with HarfBuzz so flags, skin tones and joined emoji come out as one picture), and understands the text markup below. No Bluetooth.
- `emoji.py` and `emoji_data.json`: the Unicode emoji list for the web page's picker, filtered to what the system emoji font can draw. Rebuild the JSON with `tools/build_emoji_data.py` when Unicode adds emoji.
- `sources.py`: fetches stock quotes (Yahoo), weather, sunrise and places (Open-Meteo) and tides (NOAA, United States only), reads RSS and Atom feeds for headlines, reads Maryland's CHART traffic feeds (travel times and incidents), works out the moon's phase, and turns them into marked-up text.
- `controller.py`: `SignController` owns the Bluetooth connection and the current mode. Every front end goes through it. A live mode is a function that returns a list of pages (`Page`, which can override colour, layout and seconds); the controller re-sends when the text changes and, with several pages, sends the next one when the current page's time is up. Mode changes hold `_mode_lock` from stopping the old mode to starting the new task, so overlapping requests cannot leave a task running that nothing can stop. It disconnects after 25 idle seconds so the phone app can get in. A `Pin` (set with `set_pin`) takes one or both ends of the sign: `size` then gives the area left for content, `_send` adds the pinned areas to every transfer, and a background task re-sends the current picture when the pinned minute changes.
- Front ends: `cli.py` (uses a controller directly), `web.py` (aiohttp, serves `static/index.html` and a JSON API under `/api/`), `mcp_server.py` and `tui.py` (thin HTTP clients of the web app, because the web app holds the one connection; `tui.py` is a Textual app that draws the sign with half-block characters from `/api/screen`).

The sign is sent pictures, never text commands: text is always rendered on the host first.

Text markup, handled in `render.py` and usable from every front end:

- `{red}` or `{#ff8800}` changes the colour of what follows; `{}` changes it back.
- `{icon:☀️}` at the very start draws that emoji large at the left edge. `{icon:I-270}`, `{icon:US 40}` or `{icon:MD 27}` draws that road's route marker instead.
- `\n` (or a real newline) starts a second line.
- The `twoline` layout is like `auto`, but text that has to scroll is split over two lines that scroll together; the news headlines can use it.
- `{col}` starts a new column when the picture is still; the 3-day outlook uses it. Columns that do not fit are run together and scrolled.

To add a kind of live content: write the fetcher and text builder in `sources.py`, add a `start_*` method to `SignController` that calls `_run_mode`, then expose it in `web.py`, `static/index.html`, `mcp_server.py` and `cli.py`.

## Protocol facts that constrain any code

- The sign is **Bluetooth Low Energy only**. There is no Wi-Fi, cloud or official API.
- GATT service `0000fff0-0000-1000-8000-00805f9b34fb`, write/notify characteristic `0000fff1-0000-1000-8000-00805f9b34fb`.
- Frames start with `0x01` and end with `0x03`; bytes `0x01` to `0x03` inside a frame are sent as `0x02` followed by the byte XOR `0x04`.
- The sign accepts **one connection at a time**. The CoolLED1248 phone app must be closed before anything else can connect.
- Commands differ by device family (CoolLEDX, CoolLEDM, CoolLEDU, CoolLEDUX, CoolLEDUD). This sign is CoolLEDUX, and that is the only family the code supports. UX uses a compressed "program" format with its own CRC-32 variant (not zlib's); the details are in `protocol.py` and in the "First contact" section of `NOTES.md`.
- The sign refuses a program it has been sent before (start reply `02 01`). `controller.build_transfer` makes each transfer unique with a counter; keep that when changing how transfers are built.
- A program with several content blocks shows them all at once, each in its own area (start column and width), and each area can scroll or stand still on its own. It does not alternate between them, so pages are sent one at a time. The pinned time, temperature and stocks use this.
- What the sign displays can only be checked by looking at it. An acknowledged transfer proves the sign accepted the data, not that it looks right.

## Prior work to build on rather than re-derive

- [oe7set/CoolLedDiy](https://github.com/oe7set/CoolLedDiy): the only one that covers CoolLEDUX, and the source of the protocol facts used here. Its licence is "TBD", so read it for facts but do not copy code from it.
- [UpDryTwist/coolledx-driver](https://github.com/UpDryTwist/coolledx-driver) (MIT): CoolLEDX only, and its latest commit does not work. Useful for the older command set.
- [eigger/hass-ble-led-sign](https://github.com/eigger/hass-ble-led-sign) (MIT): the older 1248 format only.

For anything these do not cover, the fallbacks in `NOTES.md` are decompiling the vendor APK with `jadx` (command builders under `com/jtkj/led1248/`) or capturing traffic with an Android HCI snoop log.

## Repo conventions

- The vendor APK is never committed. `.gitignore` excludes `apk/` and `*.apk`; the download URL and SHA-256 are in `NOTES.md`. It has only been inspected statically and has never been installed or run.
- `NOTES.md` is the research log: dated findings, open questions and next steps. Record new protocol findings there. `README.md` stays a short public overview.
- `NOTES.md` was started on a Hyper-V VM with no Bluetooth adapter, which is what its "Hardware gap" section describes. The Mac this repo now lives on reaches the sign with its own Bluetooth.
- A sibling project, `~/lepro` (a Lepro lamp controller with a web control panel), is the model for what this may become.
