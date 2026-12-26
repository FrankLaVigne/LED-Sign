# LED-Sign

Control a Bluetooth full-colour LED window sign from your own code. The sign is a 32" × 6" P5 RGB panel (144 × 24 pixels, CoolLEDUX family) that normally runs from the CoolLED1248 phone app. The plan is to push live content to it on a schedule: weather, stock quotes, images and graphics.

> **Status:** working. A web app, a command line and an MCP server can put messages, emoji, clocks, a stock ticker, weather, news headlines and a countdown on the sign. See [NOTES.md](NOTES.md) for the research behind it.

## Requirements

- [uv](https://docs.astral.sh/uv/) and a computer with Bluetooth in range of the sign.
- The CoolLED1248 phone app must be closed, or the phone's Bluetooth off. The sign accepts one connection at a time and is invisible to everything else while the app is connected.
- Only the CoolLEDUX family of signs is supported.

## Web app

```sh
uv run sign-web
```

Then open <http://127.0.0.1:8000>. The page has a live preview of the sign and one tab per kind of content:

| Tab | What it shows |
|---|---|
| Message | Text and emoji, in any colour. "More emoji…" opens a searchable picker with every emoji your computer can draw, including flags and skin tones. Text that fits stays still on one or two lines; longer text scrolls left. |
| Image | A picture from your device or from a web address, scaled to show all of it, to fill the sign, stretched, or scrolling past. |
| Clock | The time and date, or a world clock for the cities you list: up to three side by side per screen, a city by itself with its date, or all of them scrolling. |
| Stocks | A scrolling ticker: price and the day's change in green or red. |
| Weather | An icon, the temperature, and today's high and low, for one or more towns or postal codes. Optional extra pages show the next 24 hours, the next 36 hours hour by hour, a 3-day outlook, sunrise and sunset, the hours of daylight today and tomorrow, high and low tide (United States coasts) and the phase of the moon, and it can take turns with the clock. |
| News | The newest headlines from RSS or Atom feeds: pick from a few named feeds or paste any feed's address. Headlines take turns, on one line or split over two lines of smaller letters, fill the whole sign with two still lines a screen at a time, or all scroll past on one line, and can be kept or left out by the words they mention. |
| Quote | The quote of the day and who said it, on still two-line screens or scrolling. |
| Traffic | Maryland only: how long timed stretches of road are taking, and incidents on the roads you name between two places, each with its Interstate, US or Maryland route marker. |
| Countdown | The number of days left until a date. |
| Loop | Your own list of pages (messages, clock, weather, countdown, stocks, news, quote of the day, world clock) that take turns, each for the number of seconds you choose. |

On a holiday the clock and a city's own world clock screen show an emoji next to the day, and a countdown to a holiday shows one at the left: New Year's Eve and Day, Valentine's Day, St Patrick's Day, Easter, the Fourth of July, Halloween, Thanksgiving (United States), Christmas Eve and Christmas.

The Weather tab can also show each weather alert in force at a place on a page of its own, from when it is issued until it ends. Alerts come from the US [National Weather Service](https://www.weather.gov/) and cover the United States only. United States ZIP codes are looked up with [Zippopotam.us](https://zippopotam.us/).

The card above the tabs can pin the time, and the temperature at a place, to the left or right quarter or third of the sign. Stocks can take an area of the same size at the other end, one at a time: the symbol in green, red or yellow over the day's change. Everything else is then shown in the rest of the sign and scrolls past the pinned parts. The time is redrawn each minute, which starts a scrolling message again from its beginning.

Everything except a plain message keeps itself up to date for as long as the web app is running. The bar under the preview says what is running, and its "Stop updating" button freezes the sign on what it shows. Sending a message also stops whatever was running.

By default only this computer can open the page. `uv run sign-web --host 0.0.0.0` lets other devices on your network use it, such as a phone. There is no password, so anyone on that network can then change the sign.

The emoji list in `src/led_sign/emoji_data.json` is built from Unicode's `emoji-test.txt` (Unicode License v3) by `tools/build_emoji_data.py`. Stock prices come from Yahoo Finance's unofficial chart endpoint and can be delayed. Weather and place lookups come from [Open-Meteo](https://open-meteo.com/). Tide times come from [NOAA](https://tidesandcurrents.noaa.gov/), which covers United States coasts only; the nearest station within 80 km is used. The phase of the moon is worked out on your computer from the average length of the lunar cycle, so the date of the next full or new moon can be a day out. News headlines are read from the feeds you choose; the app fetches whatever address you give it, at most every minute. The quote of the day is provided by [ZenQuotes API](https://zenquotes.io/), with [FavQs](https://favqs.com/) as a stand-in. Traffic comes from the Maryland Department of Transportation's [CHART](https://chart.maryland.gov/) feeds; it is the state's timing of set stretches of road, not a door-to-door drive time. None of these needs an account or a key.

## Command line

```sh
uv run sign "Hello world"                  # show one sentence
uv run sign                                # keep typing sentences, one per line
uv run sign -c "#ff8800" "On sale"         # pick the text colour
uv run sign "Line one\nLine two"            # two lines
uv run sign "I ❤️ bacon 🐷"                 # emoji are drawn in colour
uv run sign "Now {red}half price{}"        # colour part of the text
uv run sign --clock                        # time and date
uv run sign --world-clock "UTC; DC; Tokyo" # times around the world, scrolling
uv run sign --world-clock "UTC; DC; Tokyo" --columns   # side by side, standing still
uv run sign --stocks "AAPL, MSFT"          # stock ticker
uv run sign --weather "Baltimore; 90210" --with-clock
uv run sign --weather Baltimore --forecast --outlook   # add next 24 hours and 3 days
uv run sign --weather Baltimore --sun --tides --moon   # add sunrise, tides and the moon
uv run sign --news "BBC, NPR" --only "Ravens, Orioles"   # headlines, filtered
uv run sign --countdown 2027-01-01 --label "New Year"
uv run sign --preview out.png "Hi"         # draw to a file instead of the sign
uv run sign --scan                         # list the signs in range
```

The modes from `--clock` down to `--countdown` run until you press Ctrl-C. `uv run sign --help` lists every option. The command line connects to the sign itself, so stop it before starting the web app, and the other way round.

## Terminal app

`uv run sign-tui` shows what is on the sign, drawn in the terminal, with a tab for each kind of content and one for the pinned time and temperature. It talks to the web app, so `uv run sign-web` has to be running; `--url` or `LED_SIGN_URL` says where. A terminal at least 146 columns wide shows the sign pixel for pixel. Ctrl-S stops updates and Ctrl-Q quits.

## MCP server for AI agents

`uv run sign-mcp` is an [MCP](https://modelcontextprotocol.io/) server with tools to show a message, the clock, a world clock, stocks, weather, news headlines, the quote of the day, a countdown or a loop of pages, to stop updates, and to read the sign's status. It talks to the web app, so `uv run sign-web` has to be running. Set `LED_SIGN_URL` if the web app is not at `http://127.0.0.1:8000`.

The repo's `.mcp.json` registers it for Claude Code when you work in this folder. For another client, point it at:

```sh
uv run --directory /path/to/LED-Sign sign-mcp
```

## Tests

```sh
uv run pytest
```

The tests never use Bluetooth or the network.

## How it works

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
- **Rendering:** text, emoji and icons are drawn as a picture on the host and then sent to the sign.
- **Scheduling:** the web app keeps live content fresh and, when a mode has several pages, sends the next one every 15 seconds.

## Still to come
- Simple animations
- Brightness and on/off control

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
