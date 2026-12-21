# LED-Sign

Control a Bluetooth full-colour LED window sign from your own code. The sign is a 32" × 6" P5 RGB panel (144 × 24 pixels, CoolLEDUX family) that normally runs from the CoolLED1248 phone app. The plan is to push live content to it on a schedule: weather, stock quotes, images and graphics.

> **Status:** a command-line app can put text, emoji and a clock on the sign. Scheduled content and a web control panel are still to come. See [NOTES.md](NOTES.md) for the research behind it.

## Show a sentence on the sign

You need [uv](https://docs.astral.sh/uv/) and a computer with Bluetooth in range of the sign. Close the CoolLED1248 phone app first: the sign accepts one connection at a time and is invisible to everything else while the app is connected.

```sh
uv run sign "Hello world"            # show one sentence
uv run sign                          # keep typing sentences, one per line
uv run sign -c "#ff8800" "On sale"   # pick the text colour
uv run sign "Line one\nLine two"     # two lines
uv run sign "I ❤️ bacon 🐷"           # emoji are drawn in colour
uv run sign --clock                  # time and date, updated every minute
uv run sign --preview out.png "Hi"   # draw to a file instead of the sign
uv run sign --scan                   # list the signs in range
```

Text that fits is shown still, on one or two lines, as large as possible. Longer text scrolls; `--scroll` and `--static` force one or the other. `uv run sign --help` lists every option.

Only the CoolLEDUX family is supported. Run the tests with `uv run pytest`.

## How it will work

```
data sources (weather, stocks, images)
        │
        ▼
renderer  ──►  frame (144×24 pixels, full colour)
        │
        ▼
Bluetooth LE bridge (Pi / ESP32 / USB adapter near the sign)
        │   service FFF0, characteristic FFF1
        ▼
     LED sign
```

- **Transport:** Bluetooth Low Energy, using the CoolLED protocol. It has been documented by the community, so there's no cloud API involved. So far the app talks to the sign directly from this computer's own Bluetooth.
- **Rendering:** text, charts and icons are drawn as images on the host and then sent to the sign as pictures.
- **Scheduling:** a small service rotates between screens and refreshes them every few minutes.

## Planned content
- Weather: current temperature, conditions and a 3-day outlook (from Open-Meteo)
- Stock ticker: prices and the day's change, in colour
- Images and simple animations

## Prior work this builds on
- [UpDryTwist/coolledx-driver](https://github.com/UpDryTwist/coolledx-driver): Python driver for CoolLEDX signs (MIT)
- [oe7set/CoolLedDiy](https://github.com/oe7set/CoolLedDiy): desktop app that also covers the CoolLEDU, UX and UD families
- [eigger/hass-ble-led-sign](https://github.com/eigger/hass-ble-led-sign): Home Assistant integration (MIT)

## The vendor app
The official Android app (CoolLED1248) is **not** included in this repo. To inspect it yourself, the download link and its SHA-256 checksum are in [NOTES.md](NOTES.md).

## Disclaimer
This is an independent hobby project. It is not affiliated with or endorsed by the sign's manufacturer or the makers of the CoolLED app.

## License
[MIT](LICENSE)
